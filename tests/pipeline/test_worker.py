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

from job_scout.pipeline import worker
from job_scout.pipeline.fetch import FetchOutcome, fetch_arbeitnow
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
        company_ids = [
            found[0]
            for found in conn.execute(
                "SELECT DISTINCT company_id FROM jobs "
                "WHERE company_id IS NOT NULL AND source_id IN "
                "(SELECT id FROM sources WHERE name LIKE %s)",
                (f"{prefix}-%",),
            )
        ]
        conn.execute(
            "DELETE FROM job_fetches WHERE source_run_id IN (SELECT r.id FROM source_runs r "
            "JOIN sources s ON s.id = r.source_id WHERE s.name LIKE %s)",
            (f"{prefix}-%",),
        )
        conn.execute(
            "DELETE FROM jobs WHERE source_id IN (SELECT id FROM sources WHERE name LIKE %s)",
            (f"{prefix}-%",),
        )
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


# ---- dedupe at the end of a cycle ------------------------------------------------------------

TEXT = "We are looking for a Python developer. You will build APIs and work in a small team."


def save_twins(conn: psycopg.Connection, source_id: int, count: int = 2) -> list[int]:
    """Save identical jobs of one new company, like a fetch step would, and commit."""
    company = conn.execute(
        "INSERT INTO companies (name) VALUES (%s) RETURNING id", (f"Co {uuid4().hex}",)
    ).fetchone()
    assert company is not None
    ids = []
    for _ in range(count):
        job = conn.execute(
            "INSERT INTO jobs (company_id, source_id, url, title, description) "
            "VALUES (%s, %s, %s, 'Developer', %s) RETURNING id",
            (company[0], source_id, f"https://x.test/{uuid4().hex}", TEXT),
        ).fetchone()
        assert job is not None
        ids.append(job[0])
    conn.commit()
    return ids


def save_twins_for(test_db_url: str, name: str, count: int = 2) -> list[int]:
    with psycopg.connect(test_db_url) as conn:
        row = conn.execute("SELECT id FROM sources WHERE name = %s", (name,)).fetchone()
        assert row is not None
        return save_twins(conn, row[0], count)


def duplicates_of(test_db_url: str, job_ids: list[int]) -> list[int | None]:
    with psycopg.connect(test_db_url) as conn:
        rows = conn.execute(
            "SELECT duplicate_of FROM jobs WHERE id = ANY(%s) ORDER BY id", (job_ids,)
        ).fetchall()
    return [row[0] for row in rows]


def test_a_cycle_dedupes_the_jobs_its_fetches_saved(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    (name,) = make_sources(1)
    saved: list[int] = []

    def fetch(
        conn: psycopg.Connection, client: httpx.Client, source_id: int, base_url: str
    ) -> FetchOutcome:
        saved.extend(save_twins(conn, source_id))
        outcome = claim_and_finish(conn, source_id)
        assert outcome is not None
        return outcome

    report = run_cycle(test_db_url, client, {name: fetch})

    assert report.dedupe_error is None
    assert report.duplicates == 1
    assert duplicates_of(test_db_url, saved) == [None, saved[0]]


def test_a_cycle_dedupes_what_an_earlier_cycle_left_even_if_nothing_is_fetched(
    test_db_url: str, make_sources: MakeSources, client: httpx.Client
) -> None:
    (name,) = make_sources(1)
    jobs = save_twins_for(test_db_url, name)

    report = run_cycle(test_db_url, client, {})  # the source has no parser: nothing is fetched

    assert report.results == []
    assert report.duplicates == 1
    assert duplicates_of(test_db_url, jobs) == [None, jobs[0]]


def test_the_dedupe_runs_after_every_fetch_has_finished(
    test_db_url: str,
    make_sources: MakeSources,
    client: httpx.Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = make_sources(2)
    order: list[str] = []
    real_dedupe = worker.dedupe_new_jobs

    def fetch(
        conn: psycopg.Connection, client: httpx.Client, source_id: int, base_url: str
    ) -> FetchOutcome:
        save_twins(conn, source_id, count=1)
        outcome = claim_and_finish(conn, source_id)
        assert outcome is not None
        order.append("fetch")
        return outcome

    def watching_dedupe(conn: psycopg.Connection) -> int:
        order.append("dedupe")
        return real_dedupe(conn)

    monkeypatch.setattr(worker, "dedupe_new_jobs", watching_dedupe)

    run_cycle(test_db_url, client, {first: fetch, second: fetch}, max_workers=2)

    assert order == ["fetch", "fetch", "dedupe"]


def test_a_failing_dedupe_is_reported_and_keeps_the_fetched_jobs(
    test_db_url: str,
    make_sources: MakeSources,
    client: httpx.Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (name,) = make_sources(1)

    def fetch(
        conn: psycopg.Connection, client: httpx.Client, source_id: int, base_url: str
    ) -> FetchOutcome:
        save_twins(conn, source_id)
        outcome = claim_and_finish(conn, source_id)
        assert outcome is not None
        return outcome

    def broken(conn: psycopg.Connection) -> int:
        raise RuntimeError("dedupe bug")

    with monkeypatch.context() as patch:
        patch.setattr(worker, "dedupe_new_jobs", broken)
        report = run_cycle(test_db_url, client, {name: fetch})

    assert isinstance(report.dedupe_error, RuntimeError)
    assert report.duplicates == 0
    assert fetched(report.results, name).outcome is not None  # the fetch is not undone
    with psycopg.connect(test_db_url) as conn:
        count = conn.execute(
            "SELECT count(*) FROM jobs j JOIN sources s ON s.id = j.source_id WHERE s.name = %s",
            (name,),
        ).fetchone()
    assert count == (2,)

    # the next cycle picks them up
    assert run_cycle(test_db_url, client, {}).duplicates == 1


def test_two_cycles_deduping_at_the_same_time_end_with_one_original_per_company(
    test_db_url: str,
    make_sources: MakeSources,
    client: httpx.Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (name,) = make_sources(1)
    # Two sweeps visit jobs in the same order, so they mostly handle the same job together,
    # which is harmless. This checks that the cycles do not crash or corrupt each other.
    # The company lock itself is proven in test_dedupe_concurrency.py, with two workers
    # handling two different twin jobs at once.
    pairs = [save_twins_for(test_db_url, name) for _ in range(10)]
    both_ready = Barrier(2)
    real_dedupe = worker.dedupe_new_jobs

    def meeting_dedupe(conn: psycopg.Connection) -> int:
        both_ready.wait(timeout=10)  # both cycles reach the dedupe step together
        return real_dedupe(conn)

    monkeypatch.setattr(worker, "dedupe_new_jobs", meeting_dedupe)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run_cycle, test_db_url, client, {}) for _ in range(2)]
        reports = [future.result() for future in futures]  # re-raises a crash in either cycle

    assert all(report.dedupe_error is None for report in reports)
    for pair in pairs:
        assert duplicates_of(test_db_url, pair) == [None, pair[0]]
