"""Two workers syncing sources.yaml at once. Uses real commits from separate connections."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest

from job_scout.sources.sync import SourceEntry, sync_sources

ROUNDS = 10


@pytest.fixture
def names(test_db_url: str, schema_loaded: None) -> Iterator[list[str]]:
    """Unique source names, removed again afterwards."""
    prefix = f"sync-{uuid4().hex[:8]}"
    created = [f"{prefix}-{number}" for number in range(4)]
    yield created
    with psycopg.connect(test_db_url) as conn:
        conn.execute("DELETE FROM sources WHERE name LIKE %s", (f"{prefix}-%",))


def entry(name: str) -> SourceEntry:
    return SourceEntry(name=name, kind="job_board", method="api", base_url="https://x.test")


def sync_when_ready(test_db_url: str, entries: list[SourceEntry], barrier: Barrier) -> int:
    """One worker: its own connection, waits for the other, then syncs and commits."""
    with psycopg.connect(test_db_url) as conn:
        barrier.wait(timeout=10)
        count = sync_sources(conn, entries)
        conn.commit()
        return count


def test_two_syncs_at_once_do_not_clash_or_deadlock(test_db_url: str, names: list[str]) -> None:
    kept, dropped = names[:2], names[2:]
    with psycopg.connect(test_db_url) as conn:
        sync_sources(conn, [entry(name) for name in names])  # all four start active
        conn.commit()

    for _ in range(ROUNDS):
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(sync_when_ready, test_db_url, [entry(name) for name in kept], barrier)
                for _ in range(2)
            ]
            assert [future.result() for future in futures] == [2, 2]  # re-raises a crash

    with psycopg.connect(test_db_url) as conn:
        rows = dict(
            conn.execute(
                "SELECT name, active FROM sources WHERE name = ANY(%s)", (names,)
            ).fetchall()
        )
    assert rows == {**{name: True for name in kept}, **{name: False for name in dropped}}


def test_two_syncs_with_different_files_at_once_do_not_deadlock(
    test_db_url: str, names: list[str]
) -> None:
    """Different files lock the rows in different orders: without taking turns, this deadlocks."""
    a, b, c, _ = names
    with psycopg.connect(test_db_url) as conn:
        sync_sources(conn, [entry(name) for name in names])
        conn.commit()

    for _ in range(ROUNDS):
        barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(sync_when_ready, test_db_url, [entry(a), entry(b)], barrier),
                pool.submit(sync_when_ready, test_db_url, [entry(b), entry(a), entry(c)], barrier),
            ]
            for future in futures:
                future.result()  # a DeadlockDetected in either worker fails the test
