"""Two sources repairing the same failed job at once. These tests really commit."""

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
        company_ids = [
            found[0]
            for found in conn.execute(
                "SELECT DISTINCT company_id FROM jobs WHERE company_id IS NOT NULL "
                "AND source_id = ANY(%s)",
                (ids,),
            )
        ]
        # Fetches point at runs and jobs without a cascade, so they go first. Deleting a job
        # takes its listings with it.
        conn.execute(
            "DELETE FROM job_fetches WHERE source_run_id IN "
            "(SELECT id FROM source_runs WHERE source_id = ANY(%s))",
            (ids,),
        )
        conn.execute("DELETE FROM jobs WHERE source_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM source_runs WHERE source_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM companies WHERE id = ANY(%s)", (company_ids,))
        conn.execute("DELETE FROM sources WHERE id = ANY(%s)", (ids,))


def posting(url: str) -> JobPosting:
    return JobPosting(
        company_name=f"Co {uuid4().hex}",  # a different company name per call: both are valid
        title="Python Developer",
        description="Build things.",
        url=url,
        raw={},
    )


def repair_when_ready(test_db_url: str, url: str, ids: tuple[int, int], barrier: Barrier) -> bool:
    """One worker: its own connection, waits for the other, saves and commits."""
    with psycopg.connect(test_db_url) as conn:
        barrier.wait(timeout=10)
        saved = save_posting(conn, posting(url), *ids)
        conn.commit()
        return saved


def test_when_two_sources_repair_the_same_failed_job_exactly_one_wins(
    test_db_url: str, two_sources: list[tuple[int, int]]
) -> None:
    first, second = two_sources
    with psycopg.connect(test_db_url) as conn:
        row = conn.execute("SELECT name FROM sources WHERE id = %s", (first[0],)).fetchone()
        assert row is not None
        first_name = row[0]
    for round_number in range(ROUNDS):
        url = f"https://x.test/{uuid4().hex}"
        with psycopg.connect(test_db_url) as conn:
            failure = ParseFailure(raw={"url": url}, reason="title: Field required")
            assert save_failure(conn, failure, *first) is True
        barrier = Barrier(2)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(repair_when_ready, test_db_url, url, ids, barrier)
                for ids in (first, second)
            ]
            results = [future.result() for future in futures]  # re-raises a crash

        assert sorted(results) == [False, True], f"round {round_number}"
        with psycopg.connect(test_db_url) as conn:
            rows = conn.execute("SELECT status, source_urls FROM jobs WHERE url = %s", (url,))
            [(status, links)] = rows.fetchall()
        assert status == "new"
        # The source that first failed is always remembered. The other one only if it won:
        # a skipped duplicate leaves `source_urls` alone, on purpose.
        assert first_name in links
        assert set(links.values()) == {url}


def shared_posting(url: str, company: str) -> JobPosting:
    """The same posting every time, so two workers really are saving the same thing."""
    return JobPosting(
        company_name=company, title="Python Developer", description="Build things.", url=url, raw={}
    )


def save_shared_when_ready(
    test_db_url: str, url: str, company: str, ids: tuple[int, int], barrier: Barrier
) -> bool:
    """One worker: its own connection, waits for the other, saves the posting and commits."""
    with psycopg.connect(test_db_url) as conn:
        barrier.wait(timeout=10)
        saved = save_posting(conn, shared_posting(url, company), *ids)
        conn.commit()
        return saved


def test_two_sources_saving_the_same_posting_at_once_share_one_job_and_one_fetch(
    test_db_url: str, two_sources: list[tuple[int, int]]
) -> None:
    company = f"Shared Co {uuid4().hex}"
    for round_number in range(ROUNDS):
        url = f"https://x.test/{uuid4().hex}"
        barrier = Barrier(2)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(save_shared_when_ready, test_db_url, url, company, ids, barrier)
                for ids in two_sources
            ]
            results = [future.result() for future in futures]  # re-raises a crash

        assert sorted(results) == [False, True], f"round {round_number}"
        with psycopg.connect(test_db_url) as conn:
            [(job_id,)] = conn.execute("SELECT id FROM jobs WHERE url = %s", (url,)).fetchall()
            fetched = conn.execute(
                "SELECT job_id, extraction_status FROM job_fetches WHERE url = %s", (url,)
            ).fetchall()
            listed = conn.execute(
                "SELECT source_id FROM job_listings WHERE listing_url = %s", (url,)
            ).fetchall()
        assert fetched == [(job_id, "done")], f"round {round_number}"  # one row, not two
        # Each source shows the job, so each has its own listing, and none is doubled.
        assert sorted(row[0] for row in listed) == sorted(source for source, _ in two_sources)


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
            save_posting(fast, shared_posting(url, company), source_id, run_id)
            fast.commit()
        save_posting(slow, shared_posting(url, company), source_id, run_id)  # must not raise
        slow.commit()

    with psycopg.connect(test_db_url) as conn:
        rows = conn.execute(
            "SELECT first_seen <= last_seen FROM job_listings WHERE listing_url = %s", (url,)
        ).fetchall()
    assert rows == [(True,)]
