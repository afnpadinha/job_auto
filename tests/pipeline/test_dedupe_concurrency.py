"""Dedupe with several workers at once, and the sweep. These tests really commit.

The `db` fixture rolls back and cannot be shared between connections, and the sweep commits
by itself, so the rows are created committed and deleted by hand afterwards.
"""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest

from job_scout.pipeline.dedupe import dedupe_job, dedupe_new_jobs

TEXT = "We are looking for a Python developer. You will build APIs and work in a small team."
ROUNDS = 10

# Makes one company with this many identical jobs and returns the job ids.
MakeJobs = Callable[[int], list[int]]


@pytest.fixture
def make_jobs(test_db_url: str, schema_loaded: None) -> Iterator[MakeJobs]:
    """Return a function that creates a committed company with identical new jobs."""
    with psycopg.connect(test_db_url) as conn:
        row = conn.execute(
            "INSERT INTO sources (name, kind, method, base_url) "
            "VALUES (%s, 'job_board', 'api', 'https://x.test') RETURNING id",
            (f"dedupe-{uuid4().hex}",),
        ).fetchone()
    assert row is not None
    source_id = row[0]
    company_ids: list[int] = []

    def create(count: int) -> list[int]:
        with psycopg.connect(test_db_url) as conn:
            company = conn.execute(
                "INSERT INTO companies (name) VALUES (%s) RETURNING id", (f"Co {uuid4().hex}",)
            ).fetchone()
            assert company is not None
            company_ids.append(company[0])
            ids = []
            for _ in range(count):
                job = conn.execute(
                    "INSERT INTO jobs (company_id, source_id, url, title, description) "
                    "VALUES (%s, %s, %s, 'Developer', %s) RETURNING id",
                    (company[0], source_id, f"https://x.test/{uuid4().hex}", TEXT),
                ).fetchone()
                assert job is not None
                ids.append(job[0])
        return ids

    yield create

    with psycopg.connect(test_db_url) as conn:
        conn.execute("DELETE FROM jobs WHERE source_id = %s", (source_id,))
        conn.execute("DELETE FROM companies WHERE id = ANY(%s)", (company_ids,))
        conn.execute("DELETE FROM sources WHERE id = %s", (source_id,))


def duplicates_of(test_db_url: str, job_ids: list[int]) -> dict[int, int | None]:
    with psycopg.connect(test_db_url) as conn:
        rows = conn.execute(
            "SELECT id, duplicate_of FROM jobs WHERE id = ANY(%s)", (job_ids,)
        ).fetchall()
    return dict(rows)


def dedupe_when_ready(test_db_url: str, job_id: int, barrier: Barrier) -> int | None:
    """One worker: its own connection, waits for the other, then dedupes its job."""
    with psycopg.connect(test_db_url) as conn:
        barrier.wait(timeout=10)
        found = dedupe_job(conn, job_id)
        conn.commit()
        return found


def sweep(test_db_url: str, barrier: Barrier) -> int:
    with psycopg.connect(test_db_url) as conn:
        barrier.wait(timeout=10)
        return dedupe_new_jobs(conn)


def test_two_copies_deduped_at_the_same_time_give_exactly_one_original(
    test_db_url: str, make_jobs: MakeJobs
) -> None:
    for _ in range(ROUNDS):
        first, second = make_jobs(2)
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(dedupe_when_ready, test_db_url, job, barrier) for job in (first, second)
            ]
            for future in futures:
                future.result()  # re-raises a crash in either worker

        result = duplicates_of(test_db_url, [first, second])
        originals = [job for job, original in result.items() if original is None]
        assert len(originals) == 1, f"expected one original, got {result}"
        (original,) = originals
        assert all(result[job] == original for job in (first, second) if job != original)


def test_two_sweeps_at_the_same_time_leave_one_original_per_company(
    test_db_url: str, make_jobs: MakeJobs
) -> None:
    jobs = make_jobs(5)
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(sweep, test_db_url, barrier) for _ in range(2)]
        for future in futures:
            future.result()

    result = duplicates_of(test_db_url, jobs)
    originals = [job for job, original in result.items() if original is None]
    assert len(originals) == 1
    assert all(result[job] == originals[0] for job in jobs if job != originals[0])


def test_the_sweep_dedupes_new_jobs_and_leaves_failed_ones(
    test_db_url: str, make_jobs: MakeJobs
) -> None:
    first, second = make_jobs(2)
    with psycopg.connect(test_db_url) as conn:
        conn.execute(
            "INSERT INTO jobs (company_id, source_id, url, status) "
            "SELECT company_id, source_id, 'https://x.test/failed-' || id, 'extraction_failed' "
            "FROM jobs WHERE id = %s",
            (first,),
        )
        assert dedupe_new_jobs(conn) == 1
        assert dedupe_new_jobs(conn) == 0  # everything is done: nothing left to find

    assert duplicates_of(test_db_url, [first, second]) == {first: None, second: first}
