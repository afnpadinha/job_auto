"""The Arbeitnow fetch step against a real test Postgres, with a fake HTTP server.

The step commits by itself, so these tests commit real rows. The `source_id` fixture
deletes everything it created afterwards, to keep other tests clean.
"""

from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest

from job_scout.pipeline import fetch
from job_scout.pipeline.fetch import FetchOutcome, fetch_arbeitnow
from job_scout.pipeline.trigger import close_abandoned_runs
from job_scout.sources.errors import FetchError

Handler = Callable[[httpx.Request], httpx.Response]

API_URL = "https://board.test/api/jobs"  # what sources.base_url holds in these tests

ENGLISH_TEXT = (
    "We are looking for an experienced software engineer to join our team in Berlin. "
    "You will build modern web applications and work closely with your colleagues. "
    "We offer a flexible work model, regular training and a friendly environment. "
    "Please send us your complete application documents."
)
GERMAN_TEXT = (
    "Wir suchen einen erfahrenen Softwareentwickler für unser Team in Berlin. "
    "Du entwickelst moderne Webanwendungen und arbeitest eng mit den Kollegen zusammen. "
    "Wir bieten dir ein flexibles Arbeitsmodell, regelmäßige Weiterbildungen und ein "
    "freundliches Umfeld. Bitte sende uns deine vollständigen Bewerbungsunterlagen."
)


# ---- helpers -------------------------------------------------------------------------------


def item(slug: str, *, company: str = "Acme", text: str | None = None, **changes: Any) -> dict:
    """One posting shaped like the Arbeitnow API returns it.

    Each slug gets its own text unless one is given: the same text at the same company and
    place is the same job, and most tests want separate jobs.
    """
    if text is None:
        text = f"{ENGLISH_TEXT} Reference {slug}."
    base: dict[str, Any] = {
        "slug": slug,
        "company_name": company,
        "title": "Python Developer",
        "description": f"<p>{text}</p>",
        "remote": True,
        "url": f"https://www.arbeitnow.com/jobs/{slug}",
        "tags": [],
        "job_types": [],
        "location": "Berlin",
        "created_at": 1764700000,
    }
    return base | changes


def client_for(handler: Handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def client_returning(items: list[dict]) -> tuple[httpx.Client, list[httpx.Request]]:
    """A client that serves one page of postings, and the list of requests it received."""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"data": items})

    return client_for(handler), calls


@pytest.fixture
def source_id(test_db_url: str, schema_loaded: None) -> Iterator[int]:
    """A committed source for the step to fetch, removed with everything it saved."""
    with psycopg.connect(test_db_url) as conn:
        row = conn.execute(
            "INSERT INTO sources (name, kind, method, base_url) "
            "VALUES (%s, 'job_board', 'api', 'https://x.test') RETURNING id",
            (f"fetch-{uuid4().hex[:8]}",),
        ).fetchone()
    assert row is not None
    created = row[0]
    try:
        yield created
    finally:
        with psycopg.connect(test_db_url) as conn:
            job_ids = [
                found[0]
                for found in conn.execute(
                    "SELECT job_id FROM job_listings WHERE source_id = %s", (created,)
                )
            ]
            company_ids = [
                found[0]
                for found in conn.execute(
                    "SELECT DISTINCT company_id FROM jobs WHERE id = ANY(%s)", (job_ids,)
                )
            ]
            conn.execute(
                "DELETE FROM job_fetches WHERE source_run_id IN "
                "(SELECT id FROM source_runs WHERE source_id = %s)",
                (created,),
            )
            conn.execute("DELETE FROM jobs WHERE id = ANY(%s)", (job_ids,))
            conn.execute("DELETE FROM source_runs WHERE source_id = %s", (created,))
            conn.execute("DELETE FROM sources WHERE id = %s", (created,))
            conn.execute("DELETE FROM companies WHERE id = ANY(%s)", (company_ids,))


def run_fetch(
    test_db_url: str, source: int, client: httpx.Client, base_url: str = API_URL
) -> FetchOutcome | None:
    """Fetch on a connection of its own, like a worker does."""
    with psycopg.connect(test_db_url) as conn:
        return fetch_arbeitnow(conn, client, source, base_url)


def rows(test_db_url: str, sql: str, params: tuple = ()) -> list[tuple]:
    """Read through a fresh connection, so only committed data is visible."""
    with psycopg.connect(test_db_url) as conn:
        return conn.execute(sql, params).fetchall()


def run_row(test_db_url: str, run_id: int) -> tuple:
    return rows(
        test_db_url,
        "SELECT finished_at IS NOT NULL, found, new, failed, error, error_type "
        "FROM source_runs WHERE id = %s",
        (run_id,),
    )[0]


def job_count(test_db_url: str, source: int) -> int:
    """The jobs this source lists."""
    return rows(test_db_url, "SELECT count(*) FROM job_listings WHERE source_id = %s", (source,))[
        0
    ][0]


# ---- a normal fetch ------------------------------------------------------------------------


def test_a_fetch_lists_each_job_on_its_source_with_the_boards_link(
    test_db_url: str, source_id: int
) -> None:
    client, _ = client_returning([item("a")])

    run_fetch(test_db_url, source_id, client)

    listed = rows(
        test_db_url,
        "SELECT l.listing_url, j.canonical_url FROM job_listings l JOIN jobs j ON j.id = l.job_id "
        "WHERE l.source_id = %s",
        (source_id,),
    )
    assert listed == [(item("a")["url"], item("a")["url"])]


def test_a_fetch_saves_the_postings_and_closes_the_run(test_db_url: str, source_id: int) -> None:
    items = [item("a"), item("b"), item("c", company="Beta")]
    client, calls = client_returning(items)

    outcome = run_fetch(test_db_url, source_id, client)

    assert outcome is not None
    assert (outcome.found, outcome.new, outcome.failed, outcome.dropped) == (3, 3, 0, 0)
    assert outcome.error is None
    assert len(calls) == 1  # one request: only the first page
    assert run_row(test_db_url, outcome.run_id) == (True, 3, 3, 0, None, None)
    saved = rows(
        test_db_url,
        "SELECT j.canonical_url, f.source_run_id, j.status FROM jobs j "
        "JOIN job_fetches f ON f.job_id = j.id JOIN job_listings l ON l.job_id = j.id "
        "WHERE l.source_id = %s ORDER BY j.canonical_url",
        (source_id,),
    )
    assert saved == [(i["url"], outcome.run_id, "new") for i in items]
    companies = rows(
        test_db_url,
        "SELECT DISTINCT c.name FROM jobs j JOIN companies c ON c.id = j.company_id "
        "JOIN job_listings l ON l.job_id = j.id WHERE l.source_id = %s ORDER BY c.name",
        (source_id,),
    )
    assert companies == [("Acme",), ("Beta",)]


def test_two_postings_with_the_same_text_are_one_job(test_db_url: str, source_id: int) -> None:
    same = [item("a", text=ENGLISH_TEXT), item("b", text=ENGLISH_TEXT)]
    client, _ = client_returning(same)

    outcome = run_fetch(test_db_url, source_id, client)

    assert outcome is not None
    assert (outcome.found, outcome.new) == (2, 1)  # the second is a job we already have
    assert job_count(test_db_url, source_id) == 2  # both links are listed...
    jobs = rows(
        test_db_url,
        "SELECT count(DISTINCT job_id) FROM job_listings WHERE source_id = %s",
        (source_id,),
    )
    assert jobs == [(1,)]  # ...on one job


def test_fetching_the_same_page_twice_adds_nothing_new(test_db_url: str, source_id: int) -> None:
    client, _ = client_returning([item("a"), item("b")])

    first = run_fetch(test_db_url, source_id, client)
    second = run_fetch(test_db_url, source_id, client)

    assert first is not None
    assert second is not None
    assert (first.found, first.new) == (2, 2)
    assert (second.found, second.new) == (2, 0)
    assert job_count(test_db_url, source_id) == 2
    finished = rows(
        test_db_url,
        "SELECT count(*) FROM source_runs WHERE source_id = %s AND finished_at IS NOT NULL",
        (source_id,),
    )
    assert finished == [(2,)]


def test_postings_that_are_not_english_or_not_readable_are_handled(
    test_db_url: str, source_id: int
) -> None:
    unreadable = item("bad")
    del unreadable["description"]
    items = [
        item("en1"),
        item("en2"),
        item("de", title="Softwareentwickler (m/w/d)", text=GERMAN_TEXT),
        unreadable,
    ]
    client, _ = client_returning(items)

    outcome = run_fetch(test_db_url, source_id, client)

    assert outcome is not None
    # found counts everything the API returned, including the German one
    assert (outcome.found, outcome.new, outcome.failed, outcome.dropped) == (4, 2, 1, 1)
    assert run_row(test_db_url, outcome.run_id) == (True, 4, 2, 1, None, None)
    saved = rows(
        test_db_url,
        "SELECT j.canonical_url, j.status FROM jobs j JOIN job_listings l ON l.job_id = j.id "
        "WHERE l.source_id = %s ORDER BY j.canonical_url",
        (source_id,),
    )
    assert saved == [
        ("https://www.arbeitnow.com/jobs/en1", "new"),
        ("https://www.arbeitnow.com/jobs/en2", "new"),
    ]  # neither the German posting nor the unreadable one is a job
    staged = rows(
        test_db_url,
        "SELECT extraction_status, job_id, last_error FROM job_fetches WHERE url = %s",
        (unreadable["url"],),
    )
    assert [(status, job) for status, job, _ in staged] == [("failed", None)]
    assert "description" in staged[0][2]


def test_a_posting_the_database_cannot_store_loses_only_that_posting(
    test_db_url: str, source_id: int
) -> None:
    # Postgres text cannot hold a NUL character
    items = [item("good"), item("nul", text=ENGLISH_TEXT + "\x00")]
    client, _ = client_returning(items)

    outcome = run_fetch(test_db_url, source_id, client)

    assert outcome is not None
    assert (outcome.found, outcome.new, outcome.failed) == (2, 1, 1)
    assert outcome.error is None
    assert run_row(test_db_url, outcome.run_id) == (True, 2, 1, 1, None, None)
    assert job_count(test_db_url, source_id) == 1


# ---- a failed fetch ------------------------------------------------------------------------


def timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("too slow", request=request)


def no_network(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("name resolution failed", request=request)


@pytest.mark.parametrize(
    ("handler", "error_type", "reason"),
    [
        (lambda request: httpx.Response(503), "http_error", "HTTP 503"),
        (lambda request: httpx.Response(403), "blocked", "HTTP 403"),
        (lambda request: httpx.Response(429), "blocked", "HTTP 429"),
        (timeout, "timeout", "timeout after 20s"),
        (no_network, "network", "ConnectError"),
        (lambda request: httpx.Response(200, text="<html>down</html>"), "bad_response", "JSON"),
        (lambda request: httpx.Response(200, json={}), "bad_response", "no 'data' list"),
    ],
    ids=["503", "403", "429", "timeout", "network", "not json", "no data list"],
)
def test_a_failed_fetch_closes_the_run_with_the_type_and_the_reason(
    test_db_url: str, source_id: int, handler: Handler, error_type: str, reason: str
) -> None:
    outcome = run_fetch(test_db_url, source_id, client_for(handler))

    assert outcome is not None
    assert isinstance(outcome.error, FetchError)
    assert outcome.error.error_type == error_type
    assert (outcome.found, outcome.new, outcome.failed) == (0, 0, 0)
    finished, found, new, failed, error, saved_type = run_row(test_db_url, outcome.run_id)
    assert (finished, found, new, failed, saved_type) == (True, 0, 0, 0, error_type)
    assert error is not None
    assert reason in error
    assert job_count(test_db_url, source_id) == 0


def test_an_unexpected_error_is_logged_on_the_run_and_raised(
    test_db_url: str, source_id: int
) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        run_fetch(test_db_url, source_id, client_for(broken))

    [(run_id,)] = rows(test_db_url, "SELECT id FROM source_runs WHERE source_id = %s", (source_id,))
    assert run_row(test_db_url, run_id) == (True, 0, 0, 0, "RuntimeError: boom", "other")


def test_an_error_while_saving_rolls_back_every_posting_and_is_logged(
    test_db_url: str, source_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_save = fetch.save_posting
    calls: list[int] = []

    def second_save_breaks(*args: Any, **kwargs: Any) -> bool:
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("database broke")
        return real_save(*args, **kwargs)

    monkeypatch.setattr(fetch, "save_posting", second_save_breaks)
    client, _ = client_returning([item("a"), item("b"), item("c")])

    with pytest.raises(RuntimeError, match="database broke"):
        run_fetch(test_db_url, source_id, client)

    assert job_count(test_db_url, source_id) == 0  # the first posting was rolled back too
    [(run_id,)] = rows(test_db_url, "SELECT id FROM source_runs WHERE source_id = %s", (source_id,))
    assert run_row(test_db_url, run_id) == (
        True,
        0,
        0,
        0,
        "RuntimeError: database broke",
        "other",
    )


def test_the_fetch_goes_to_the_address_it_is_given(test_db_url: str, source_id: int) -> None:
    requested: list[str] = []

    def server(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url.copy_with(query=None)))
        return httpx.Response(200, json={"data": []})

    run_fetch(test_db_url, source_id, client_for(server), base_url="https://other.test/v2/jobs")

    assert requested == ["https://other.test/v2/jobs"]


# ---- a run that was closed while its worker was slow ---------------------------------------


def test_a_page_that_arrives_after_the_run_was_closed_as_abandoned_is_discarded(
    test_db_url: str, source_id: int
) -> None:
    def slow_server(request: httpx.Request) -> httpx.Response:
        # While this worker waits for the network, another cycle decides it has crashed.
        with psycopg.connect(test_db_url) as other:
            other.execute("UPDATE source_runs SET started_at = now() - interval '2 hours'")
            assert close_abandoned_runs(other) == 1
        return httpx.Response(200, json={"data": [item("a"), item("b")]})

    outcome = run_fetch(test_db_url, source_id, client_for(slow_server))

    assert outcome is not None
    assert isinstance(outcome.error, FetchError)
    assert job_count(test_db_url, source_id) == 0  # the late page was not saved
    finished, found, new, failed, error, error_type = run_row(test_db_url, outcome.run_id)
    assert (finished, found, new, failed, error_type) == (True, 0, 0, 0, "other")
    assert error == "abandoned: run was still open after 12 minutes"  # the record is intact


def test_the_abandon_sweep_cannot_close_a_run_while_its_postings_are_being_saved(
    test_db_url: str, source_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    sweeps: list[int] = []
    real_save = fetch.save_posting

    def sweep_in_the_middle_of_the_save(*args: Any, **kwargs: Any) -> bool:
        if not sweeps:  # once, while this worker's transaction holds its run's lock
            with psycopg.connect(test_db_url) as other:
                other.execute("SET lock_timeout = '3s'")  # waiting would fail, not hang
                sweeps.append(close_abandoned_runs(other))
        return real_save(*args, **kwargs)

    def server(request: httpx.Request) -> httpx.Response:
        with psycopg.connect(test_db_url) as other:  # the run now looks old, but is still open
            other.execute("UPDATE source_runs SET started_at = now() - interval '2 hours'")
        return httpx.Response(200, json={"data": [item("a"), item("b")]})

    monkeypatch.setattr(fetch, "save_posting", sweep_in_the_middle_of_the_save)

    outcome = run_fetch(test_db_url, source_id, client_for(server))

    assert sweeps == [0]  # the sweep skipped it: its worker is alive and saving
    assert outcome is not None
    assert outcome.error is None
    assert run_row(test_db_url, outcome.run_id) == (True, 2, 2, 0, None, None)
    assert job_count(test_db_url, source_id) == 2


# ---- a source that is already running ------------------------------------------------------


def test_a_source_that_is_already_running_is_skipped_without_a_request(
    test_db_url: str, source_id: int
) -> None:
    with psycopg.connect(test_db_url) as conn:
        conn.execute("INSERT INTO source_runs (source_id) VALUES (%s)", (source_id,))
    client, calls = client_returning([item("a")])

    outcome = run_fetch(test_db_url, source_id, client)

    assert outcome is None
    assert calls == []
    runs = rows(test_db_url, "SELECT count(*) FROM source_runs WHERE source_id = %s", (source_id,))
    assert runs == [(1,)]


def test_a_second_worker_skips_a_source_while_the_first_is_still_fetching(
    test_db_url: str, source_id: int
) -> None:
    entered = Event()  # the first worker has claimed the source and is waiting on the network
    release = Event()
    second_requests: list[httpx.Request] = []

    def slow_first(request: httpx.Request) -> httpx.Response:
        entered.set()
        assert release.wait(timeout=10)
        return httpx.Response(200, json={"data": [item("a")]})

    def second(request: httpx.Request) -> httpx.Response:
        second_requests.append(request)
        return httpx.Response(200, json={"data": [item("b")]})

    with ThreadPoolExecutor(max_workers=1) as pool:
        first_future = pool.submit(run_fetch, test_db_url, source_id, client_for(slow_first))
        try:
            assert entered.wait(timeout=10)
            second_outcome = run_fetch(test_db_url, source_id, client_for(second))
        finally:
            release.set()  # let the first worker finish, whatever happened above
        first_outcome = first_future.result(timeout=10)

    assert second_outcome is None
    assert second_requests == []
    assert first_outcome is not None
    assert first_outcome.new == 1
    assert job_count(test_db_url, source_id) == 1


# ---- staging -------------------------------------------------------------------------------


def test_a_fetch_stages_every_posting_and_fetching_the_page_again_adds_no_rows(
    test_db_url: str, source_id: int
) -> None:
    unreadable = item("bad")
    del unreadable["description"]
    client, _ = client_returning([item("a"), item("b"), unreadable])
    staged_sql = (
        "SELECT f.extraction_status, f.job_id IS NOT NULL FROM job_fetches f "
        "JOIN source_runs r ON r.id = f.source_run_id WHERE r.source_id = %s "
        "ORDER BY f.extraction_status"
    )

    first = run_fetch(test_db_url, source_id, client)

    assert first is not None
    assert rows(test_db_url, staged_sql, (source_id,)) == [
        ("done", True),
        ("done", True),
        ("failed", False),  # an unreadable posting is staged, linked to no job
    ]
    listings_sql = "SELECT count(*) FROM job_listings WHERE source_id = %s"
    assert rows(test_db_url, listings_sql, (source_id,)) == [(2,)]  # only jobs are listed

    second = run_fetch(test_db_url, source_id, client)

    assert second is not None
    assert len(rows(test_db_url, staged_sql, (source_id,))) == 3  # updated, not added
    assert rows(test_db_url, listings_sql, (source_id,)) == [(2,)]
    runs = rows(
        test_db_url,
        "SELECT DISTINCT source_run_id FROM job_fetches WHERE source_run_id IN "
        "(SELECT id FROM source_runs WHERE source_id = %s)",
        (source_id,),
    )
    assert runs == [(second.run_id,)]  # every row now belongs to the latest run
    attempts = rows(
        test_db_url,
        "SELECT extraction_attempts FROM job_fetches WHERE extraction_status = 'failed' "
        "AND source_run_id = %s",
        (second.run_id,),
    )
    assert attempts == [(2,)]  # failed twice
