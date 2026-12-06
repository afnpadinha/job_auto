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

from job_scout.pipeline.fetch import FetchOutcome, fetch_arbeitnow
from job_scout.pipeline.trigger import finish_run, start_run
from job_scout.pipeline.worker import FETCHERS, METHODS, Fetcher, run_cycle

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
        job_ids = [
            found[0]
            for found in conn.execute(
                "SELECT job_id FROM job_listings WHERE source_id IN "
                "(SELECT id FROM sources WHERE name LIKE %s)",
                (f"{prefix}-%",),
            )
        ]
        company_ids = [
            found[0]
            for found in conn.execute(
                "SELECT DISTINCT company_id FROM jobs WHERE id = ANY(%s)", (job_ids,)
            )
        ]
        conn.execute(
            "DELETE FROM job_fetches WHERE source_run_id IN (SELECT r.id FROM source_runs r "
            "JOIN sources s ON s.id = r.source_id WHERE s.name LIKE %s)",
            (f"{prefix}-%",),
        )
        conn.execute("DELETE FROM jobs WHERE id = ANY(%s)", (job_ids,))
        conn.execute(
            "DELETE FROM source_runs WHERE source_id IN "
            "(SELECT id FROM sources WHERE name LIKE %s)",
            (f"{prefix}-%",),
        )
        conn.execute("DELETE FROM sources WHERE name LIKE %s", (f"{prefix}-%",))
        conn.execute("DELETE FROM companies WHERE id = ANY(%s)", (company_ids,))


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
        first: lambda conn, client, source_id, base_url: claim_and_finish(conn, source_id),
        second: lambda conn, client, source_id, base_url: claim_and_finish(conn, source_id),
    }

    report = run_cycle(test_db_url, client, fetchers)

    assert {result.name for result in report.results} == {first, second}
    assert all(result.outcome is not None and result.error is None for result in report.results)
    assert report.skipped == []


def test_the_fetcher_gets_the_base_url_stored_for_its_source(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    (name,) = make_sources(1)
    with psycopg.connect(test_db_url) as conn:
        conn.execute(
            "UPDATE sources SET base_url = 'https://changed.test/api' WHERE name = %s", (name,)
        )
    seen: list[str] = []

    def fetch(
        conn: psycopg.Connection, client: httpx.Client, source_id: int, base_url: str
    ) -> FetchOutcome | None:
        seen.append(base_url)
        return claim_and_finish(conn, source_id)

    run_cycle(test_db_url, client, {name: fetch})

    assert seen == ["https://changed.test/api"]


def test_editing_a_sources_address_changes_where_the_real_fetch_goes(
    test_db_url: str, make_sources: MakeSources
) -> None:
    """The whole chain: sources row, due list, worker, Arbeitnow fetch, HTTP request."""
    (name,) = make_sources(1)
    requested: list[str] = []

    def server(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url.copy_with(query=None)))
        return httpx.Response(200, json={"data": []})

    def cycle() -> None:
        with httpx.Client(transport=httpx.MockTransport(server)) as http:
            run_cycle(test_db_url, http, {name: fetch_arbeitnow})

    with psycopg.connect(test_db_url) as conn:
        conn.execute(
            "UPDATE sources SET base_url = 'https://one.test/api' WHERE name = %s", (name,)
        )
    cycle()
    with psycopg.connect(test_db_url) as conn:
        conn.execute("UPDATE source_runs SET started_at = now() - interval '1 day'")
        conn.execute("UPDATE source_runs SET finished_at = now() - interval '1 day'")
        conn.execute(
            "UPDATE sources SET base_url = 'https://two.test/api' WHERE name = %s", (name,)
        )
    cycle()

    assert requested == ["https://one.test/api", "https://two.test/api"]


def test_a_due_source_without_a_parser_is_skipped_and_not_run(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    with_parser, without_parser = make_sources(2)
    fetchers: dict[str, Fetcher] = {
        with_parser: lambda conn, client, source_id, base_url: claim_and_finish(conn, source_id)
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


def runs_of(test_db_url: str, name: str) -> int:
    with psycopg.connect(test_db_url) as conn:
        row = conn.execute(
            "SELECT count(*) FROM source_runs r JOIN sources s ON s.id = r.source_id "
            "WHERE s.name = %s",
            (name,),
        ).fetchone()
    assert row is not None
    return row[0]


def test_a_source_whose_method_is_not_the_one_its_parser_speaks_is_skipped(
    test_db_url: str,
    make_sources: MakeSources,
    client: httpx.Client,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (name,) = make_sources(1)  # the test sources are stored with method "api"
    fetchers: dict[str, Fetcher] = {
        name: lambda conn, client, source_id, base_url: claim_and_finish(conn, source_id)
    }

    with caplog.at_level("WARNING"):
        report = run_cycle(test_db_url, client, fetchers, methods={name: "rss"})

    assert report.skipped == [name]
    assert report.results == []
    assert runs_of(test_db_url, name) == 0  # not even a run was opened
    assert "method api but its parser speaks rss" in caplog.text


def test_a_source_whose_method_matches_its_parser_is_fetched(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    (name,) = make_sources(1)
    fetchers: dict[str, Fetcher] = {
        name: lambda conn, client, source_id, base_url: claim_and_finish(conn, source_id)
    }

    report = run_cycle(test_db_url, client, fetchers, methods={name: "api"})

    assert report.skipped == []
    assert [result.name for result in report.results] == [name]


def test_the_method_guard_only_skips_the_source_that_does_not_match(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    good, bad = make_sources(2)
    fetchers: dict[str, Fetcher] = {
        good: lambda conn, client, source_id, base_url: claim_and_finish(conn, source_id),
        bad: lambda conn, client, source_id, base_url: claim_and_finish(conn, source_id),
    }

    report = run_cycle(test_db_url, client, fetchers, methods={good: "api", bad: "email"})

    assert report.skipped == [bad]
    assert [result.name for result in report.results] == [good]


def test_every_real_parser_declares_its_method_and_the_other_way_round() -> None:
    assert set(FETCHERS) == set(METHODS)


def test_a_failing_source_does_not_stop_the_others_and_its_error_is_reported(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    broken, healthy = make_sources(2)

    def explode(
        conn: psycopg.Connection, client: httpx.Client, source_id: int, base_url: str
    ) -> None:
        raise RuntimeError("parser bug")

    fetchers: dict[str, Fetcher] = {
        broken: explode,
        healthy: lambda conn, client, source_id, base_url: claim_and_finish(conn, source_id),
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
        test_db_url, client, {name: lambda conn, client, id, base_url: claim_and_finish(conn, id)}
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

    def fetch(
        conn: psycopg.Connection, client: httpx.Client, source_id: int, base_url: str
    ) -> FetchOutcome:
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

    def fetch(
        conn: psycopg.Connection, client: httpx.Client, source_id: int, base_url: str
    ) -> FetchOutcome:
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
        conn: psycopg.Connection, client: httpx.Client, source_id: int, base_url: str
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
