"""Two workers claiming the same source at once. Uses real commits from separate connections."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import psycopg
import pytest

from job_scout.pipeline.trigger import finish_run, start_run

ROUNDS = 10


@pytest.fixture
def committed_sources(test_db_url: str, schema_loaded: None) -> Iterator[list[int]]:
    """Create sources that are really committed, so other connections can see them.

    The normal `db` fixture rolls back and cannot be shared between connections, so these
    rows are deleted by hand afterwards to keep other tests clean.
    """
    ids: list[int] = []
    with psycopg.connect(test_db_url) as conn:
        for number in range(ROUNDS):
            row = conn.execute(
                "INSERT INTO sources (name, kind, method, base_url) "
                "VALUES (%s, 'job_board', 'api', 'https://x.test') RETURNING id",
                (f"race-{number}",),
            ).fetchone()
            assert row is not None
            ids.append(row[0])
    try:
        yield ids
    finally:
        with psycopg.connect(test_db_url) as conn:
            conn.execute("DELETE FROM source_runs WHERE source_id = ANY(%s)", (ids,))
            conn.execute("DELETE FROM sources WHERE id = ANY(%s)", (ids,))


def claim(test_db_url: str, source_id: int, barrier: Barrier) -> int | None:
    """One worker: its own connection, waits for the other, then tries to claim the source."""
    with psycopg.connect(test_db_url) as conn:
        barrier.wait(timeout=10)
        run_id = start_run(conn, source_id)
        conn.commit()
        return run_id


def test_two_workers_claiming_the_same_source_get_exactly_one_run(
    test_db_url: str, committed_sources: list[int]
) -> None:
    for source_id in committed_sources:
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claim, test_db_url, source_id, barrier) for _ in range(2)]
            # result() re-raises any error from a worker, so a crash fails the test
            results = [future.result() for future in futures]

        winners = [run_id for run_id in results if run_id is not None]
        assert len(winners) == 1, f"source {source_id}: expected one winner, got {results}"

    with psycopg.connect(test_db_url) as conn:
        rows = conn.execute(
            "SELECT source_id, count(*) FROM source_runs WHERE source_id = ANY(%s) "
            "GROUP BY source_id",
            (committed_sources,),
        ).fetchall()
    assert sorted(rows) == [(source_id, 1) for source_id in sorted(committed_sources)]


def test_a_finished_run_lets_the_next_worker_claim_the_source(
    test_db_url: str, committed_sources: list[int]
) -> None:
    source_id = committed_sources[0]
    with psycopg.connect(test_db_url) as conn:
        run_id = start_run(conn, source_id)
        assert run_id is not None
        conn.commit()
        assert start_run(conn, source_id) is None  # still running
        finish_run(conn, run_id)
        conn.commit()

    with psycopg.connect(test_db_url) as other:
        assert start_run(other, source_id) is not None
        other.commit()
