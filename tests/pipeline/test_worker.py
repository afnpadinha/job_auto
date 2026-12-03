"""The worker cycle against a real test Postgres, with fake fetch steps and no network.

The cycle commits and uses several connections, so the `make_sources` fixture commits real
rows and deletes them afterwards. Threads are coordinated with barriers and events, never sleeps.
"""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from uuid import uuid4

import httpx
import psycopg
import pytest

from job_scout.pipeline.fetch import FetchOutcome
from job_scout.pipeline.trigger import finish_run, start_run
from job_scout.pipeline.worker import Fetcher, run_cycle

MakeSources = Callable[[int], list[str]]


@pytest.fixture
def make_sources(test_db_url: str, schema_loaded: None) -> Iterator[MakeSources]:
    """Return a function that creates committed, due sources and gives back their names."""
    prefix = f"worker-{uuid4().hex[:8]}"

    def create(count: int) -> list[str]:
        names = [f"{prefix}-{number}" for number in range(count)]
        with psycopg.connect(test_db_url) as conn:
            for name in names:
                conn.execute(
                    "INSERT INTO sources (name, kind, method, base_url) "
                    "VALUES (%s, 'job_board', 'api', 'https://x.test')",
                    (name,),
                )
        return names

    yield create

    with psycopg.connect(test_db_url) as conn:
        conn.execute(
            "DELETE FROM source_runs WHERE source_id IN "
            "(SELECT id FROM sources WHERE name LIKE %s)",
            (f"{prefix}-%",),
        )
        conn.execute("DELETE FROM sources WHERE name LIKE %s", (f"{prefix}-%",))


@pytest.fixture
def client() -> httpx.Client:
    """A client that would fail every request: the fake fetch steps must not use it."""
    return httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(500)))


def claim_and_finish(conn: psycopg.Connection, source_id: int) -> FetchOutcome | None:
    """What a real fetch step does to the run table, without any HTTP."""
    run_id = start_run(conn, source_id)
    conn.commit()
    if run_id is None:
        return None
    finish_run(conn, run_id)
    conn.commit()
    return FetchOutcome(run_id=run_id)


def fetched(report_results: list, name: str):
    """The result of one source in a report."""
    return next(result for result in report_results if result.name == name)


def test_every_due_source_with_a_parser_is_fetched(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    first, second = make_sources(2)
    fetchers: dict[str, Fetcher] = {
        first: lambda conn, client, source_id: claim_and_finish(conn, source_id),
        second: lambda conn, client, source_id: claim_and_finish(conn, source_id),
    }

    report = run_cycle(test_db_url, client, fetchers)

    assert {result.name for result in report.results} == {first, second}
    assert all(result.outcome is not None and result.error is None for result in report.results)
    assert report.skipped == []


def test_a_due_source_without_a_parser_is_skipped_and_not_run(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    with_parser, without_parser = make_sources(2)
    fetchers: dict[str, Fetcher] = {
        with_parser: lambda conn, client, source_id: claim_and_finish(conn, source_id)
    }

    report = run_cycle(test_db_url, client, fetchers)

    assert report.skipped == [without_parser]
    assert [result.name for result in report.results] == [with_parser]
    with psycopg.connect(test_db_url) as conn:
        runs = conn.execute(
            "SELECT count(*) FROM source_runs r JOIN sources s ON s.id = r.source_id "
            "WHERE s.name = %s",
            (without_parser,),
        ).fetchone()
    assert runs == (0,)


def test_a_failing_source_does_not_stop_the_others_and_its_error_is_reported(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    broken, healthy = make_sources(2)

    def explode(conn: psycopg.Connection, client: httpx.Client, source_id: int) -> None:
        raise RuntimeError("parser bug")

    fetchers: dict[str, Fetcher] = {
        broken: explode,
        healthy: lambda conn, client, source_id: claim_and_finish(conn, source_id),
    }

    report = run_cycle(test_db_url, client, fetchers)

    broken_result = fetched(report.results, broken)
    assert isinstance(broken_result.error, RuntimeError)
    assert broken_result.outcome is None
    healthy_result = fetched(report.results, healthy)
    assert healthy_result.error is None
    assert healthy_result.outcome is not None


def test_an_abandoned_run_is_closed_and_its_source_fetched_in_the_same_cycle(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    (name,) = make_sources(1)
    with psycopg.connect(test_db_url) as conn:
        row = conn.execute("SELECT id FROM sources WHERE name = %s", (name,)).fetchone()
        assert row is not None
        stuck_run = start_run(conn, row[0])
        conn.execute(
            "UPDATE source_runs SET started_at = now() - interval '1 day' WHERE id = %s",
            (stuck_run,),
        )

    report = run_cycle(
        test_db_url, client, {name: lambda conn, client, id: claim_and_finish(conn, id)}
    )

    assert report.abandoned == 1
    assert fetched(report.results, name).outcome is not None


def test_sources_are_fetched_at_the_same_time_each_on_its_own_connection(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    names = make_sources(3)
    everyone_is_fetching = Barrier(3)
    connection_ids: list[int] = []
    lock = Lock()

    def fetch(conn: psycopg.Connection, client: httpx.Client, source_id: int) -> FetchOutcome:
        with lock:
            connection_ids.append(conn.info.backend_pid)
        # Only passes if all three fetches are running at once: one at a time would time out.
        everyone_is_fetching.wait(timeout=10)
        outcome = claim_and_finish(conn, source_id)
        assert outcome is not None
        return outcome

    report = run_cycle(test_db_url, client, dict.fromkeys(names, fetch), max_workers=3)

    assert all(result.error is None for result in report.results)
    assert len(set(connection_ids)) == 3


def test_max_workers_limits_how_many_sources_are_fetched_at_once(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    names = make_sources(4)
    lock = Lock()
    active = 0
    most_active = 0

    def fetch(conn: psycopg.Connection, client: httpx.Client, source_id: int) -> FetchOutcome:
        nonlocal active, most_active
        with lock:
            active += 1
            most_active = max(most_active, active)
        try:
            outcome = claim_and_finish(conn, source_id)
            assert outcome is not None
            return outcome
        finally:
            with lock:
                active -= 1

    run_cycle(test_db_url, client, dict.fromkeys(names, fetch), max_workers=1)

    assert most_active == 1


def test_two_workers_running_a_cycle_at_once_fetch_each_source_exactly_once(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    (name,) = make_sources(1)
    both_picked_it = Barrier(2)
    both_tried_to_claim = Barrier(2)

    def fetch(
        conn: psycopg.Connection, client: httpx.Client, source_id: int
    ) -> FetchOutcome | None:
        both_picked_it.wait(timeout=10)  # both cycles saw the source as due
        run_id = start_run(conn, source_id)
        conn.commit()
        # The winner closes its run only after the loser has tried, or the loser could win too.
        both_tried_to_claim.wait(timeout=10)
        if run_id is None:
            return None
        finish_run(conn, run_id)
        conn.commit()
        return FetchOutcome(run_id=run_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run_cycle, test_db_url, client, {name: fetch}) for _ in range(2)]
        reports = [future.result() for future in futures]  # re-raises a crash in either cycle

    outcomes = [fetched(report.results, name).outcome for report in reports]
    assert len([outcome for outcome in outcomes if outcome is not None]) == 1
    with psycopg.connect(test_db_url) as conn:
        runs = conn.execute(
            "SELECT count(*) FROM source_runs r JOIN sources s ON s.id = r.source_id "
            "WHERE s.name = %s",
            (name,),
        ).fetchone()
    assert runs == (1,)
