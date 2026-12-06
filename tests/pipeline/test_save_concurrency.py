"""Two workers saving the same posting at once. These tests really commit."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest

from job_scout.pipeline.save import save_failure, save_posting
from job_scout.pipeline.trigger import start_run
from job_scout.sources.models import JobPosting, ParseFailure

ROUNDS = 10


@pytest.fixture
def two_sources(test_db_url: str, schema_loaded: None) -> Iterator[list[tuple[int, int]]]:
    """Two committed sources, each with an open run: [(source_id, run_id), ...]."""
    prefix = f"save-{uuid4().hex[:8]}"
    pairs: list[tuple[int, int]] = []
    with psycopg.connect(test_db_url) as conn:
        for number in range(2):
            row = conn.execute(
                "INSERT INTO sources (name, kind, method, base_url) "
                "VALUES (%s, 'job_board', 'api', 'https://x.test') RETURNING id",
                (f"{prefix}-{number}",),
            ).fetchone()
            assert row is not None
            run_id = start_run(conn, row[0])
            assert run_id is not None
            pairs.append((row[0], run_id))
    yield pairs
    with psycopg.connect(test_db_url) as conn:
        ids = [source_id for source_id, _ in pairs]
        # A job belongs to no source, so these tests' jobs are the ones their fetches point at.
        job_ids = [
            found[0]
            for found in conn.execute(
                "SELECT DISTINCT job_id FROM job_fetches WHERE job_id IS NOT NULL AND "
                "source_run_id IN (SELECT id FROM source_runs WHERE source_id = ANY(%s))",
                (ids,),
            )
        ]
        company_ids = [
            found[0]
            for found in conn.execute(
                "SELECT DISTINCT company_id FROM jobs WHERE id = ANY(%s)", (job_ids,)
            )
        ]
        # Fetches point at runs and jobs without a cascade, so they go first. Deleting a job
        # takes its listings with it.
        conn.execute("DELETE FROM job_fetches WHERE job_id = ANY(%s)", (job_ids,))
        conn.execute(
            "DELETE FROM job_fetches WHERE source_run_id IN "
            "(SELECT id FROM source_runs WHERE source_id = ANY(%s))",
            (ids,),
        )
        conn.execute("DELETE FROM jobs WHERE id = ANY(%s)", (job_ids,))
        conn.execute("DELETE FROM source_runs WHERE source_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM companies WHERE id = ANY(%s)", (company_ids,))
        conn.execute("DELETE FROM sources WHERE id = ANY(%s)", (ids,))


def shared_posting(url: str, company: str, description: str) -> JobPosting:
    """The same posting for both workers of a round, so they really are saving the same thing.

    Every round needs its own text: the company is shared, and the same text at the same
    company is the same job, also across rounds.
    """
    return JobPosting(
        company_name=company,
        title="Python Developer",
        description=description,
        url=url,
        raw={},
    )


def save_shared_when_ready(
    test_db_url: str,
    url: str,
    company: str,
    ids: tuple[int, int],
    barrier: Barrier,
    description: str,
) -> bool:
    """One worker: its own connection, waits for the other, saves the posting and commits."""
    with psycopg.connect(test_db_url) as conn:
        barrier.wait(timeout=10)
        saved = save_posting(conn, shared_posting(url, company, description), *ids)
        conn.commit()
        return saved


def test_a_link_that_failed_before_is_read_by_two_sources_at_once_into_one_job(
    test_db_url: str, two_sources: list[tuple[int, int]]
) -> None:
    first, _ = two_sources
    company = f"Shared Co {uuid4().hex}"
    for round_number in range(ROUNDS):
        url = f"https://x.test/{uuid4().hex}"
        with psycopg.connect(test_db_url) as conn:
            failure = ParseFailure(raw={"url": url}, reason="title: Field required")
            save_failure(conn, failure, first[1])
            conn.commit()
        barrier = Barrier(2)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(save_shared_when_ready, test_db_url, url, company, ids, barrier, url)
                for ids in two_sources
            ]
            results = [future.result() for future in futures]  # re-raises a crash

        assert sorted(results) == [False, True], f"round {round_number}"
        with psycopg.connect(test_db_url) as conn:
            [(job_id, status)] = conn.execute(
                "SELECT id, status FROM jobs WHERE canonical_url = %s", (url,)
            ).fetchall()
            fetched = conn.execute(
                "SELECT job_id, extraction_status, extraction_attempts "
                "FROM job_fetches WHERE url = %s",
                (url,),
            ).fetchall()
        assert status == "new"
        # One fetch row, which went from failed to done; the failed try stays counted.
        assert fetched == [(job_id, "done", 1)], f"round {round_number}"


def test_two_sources_saving_the_same_posting_at_once_share_one_job_and_one_fetch(
    test_db_url: str, two_sources: list[tuple[int, int]]
) -> None:
    company = f"Shared Co {uuid4().hex}"
    for round_number in range(ROUNDS):
        url = f"https://x.test/{uuid4().hex}"
        barrier = Barrier(2)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(save_shared_when_ready, test_db_url, url, company, ids, barrier, url)
                for ids in two_sources
            ]
            results = [future.result() for future in futures]  # re-raises a crash

        assert sorted(results) == [False, True], f"round {round_number}"
        with psycopg.connect(test_db_url) as conn:
            [(job_id,)] = conn.execute(
                "SELECT id FROM jobs WHERE canonical_url = %s", (url,)
            ).fetchall()
            fetched = conn.execute(
                "SELECT job_id, extraction_status FROM job_fetches WHERE url = %s", (url,)
            ).fetchall()
            listed = conn.execute(
                "SELECT source_id FROM job_listings WHERE listing_url = %s", (url,)
            ).fetchall()
        assert fetched == [(job_id, "done")], f"round {round_number}"  # one row, not two
        # Each source shows the job, so each has its own listing, and none is doubled.
        assert sorted(row[0] for row in listed) == sorted(source for source, _ in two_sources)


def test_two_boards_showing_the_same_text_at_once_make_one_job(
    test_db_url: str, two_sources: list[tuple[int, int]]
) -> None:
    """Different links, same company, text and place: only the unique index can tell they are
    the same job, because no worker sees the other's uncommitted row."""
    company = f"Shared Co {uuid4().hex}"
    for round_number in range(ROUNDS):
        links = [f"https://x.test/{uuid4().hex}" for _ in two_sources]
        barrier = Barrier(2)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(
                    save_shared_when_ready, test_db_url, link, company, ids, barrier, links[0]
                )
                for link, ids in zip(links, two_sources, strict=True)
            ]
            results = [future.result() for future in futures]  # re-raises a crash

        assert sorted(results) == [False, True], f"round {round_number}"
        with psycopg.connect(test_db_url) as conn:
            jobs = conn.execute(
                "SELECT j.id FROM jobs j JOIN job_fetches f ON f.job_id = j.id "
                "WHERE f.url = ANY(%s) GROUP BY j.id",
                (links,),
            ).fetchall()
            fetched = conn.execute(
                "SELECT count(*), count(DISTINCT job_id) FROM job_fetches WHERE url = ANY(%s)",
                (links,),
            ).fetchall()
        assert len(jobs) == 1, f"round {round_number}"
        assert fetched == [(2, 1)], f"round {round_number}"  # two fetches, one job


def test_a_worker_that_started_its_transaction_early_can_meet_a_newer_listing(
    test_db_url: str, two_sources: list[tuple[int, int]]
) -> None:
    """`now()` is the start of the transaction, so a slow worker's `now()` can be older than the
    listing another worker has just created. `last_seen` must not go before `first_seen`."""
    source_id, run_id = two_sources[0]
    company = f"Shared Co {uuid4().hex}"
    url = f"https://x.test/{uuid4().hex}"

    with psycopg.connect(test_db_url) as slow:
        slow.execute("SELECT 1")  # the slow worker's transaction, and its now(), start here
        with psycopg.connect(test_db_url) as fast:
            save_posting(fast, shared_posting(url, company, url), source_id, run_id)
            fast.commit()
        save_posting(slow, shared_posting(url, company, url), source_id, run_id)  # must not raise
        slow.commit()

    with psycopg.connect(test_db_url) as conn:
        rows = conn.execute(
            "SELECT first_seen <= last_seen FROM job_listings WHERE listing_url = %s", (url,)
        ).fetchall()
    assert rows == [(True,)]
