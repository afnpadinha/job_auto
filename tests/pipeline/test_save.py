from datetime import UTC, datetime

import psycopg
import pytest

from job_scout.pipeline.save import find_or_create_company, save_failure, save_posting
from job_scout.pipeline.trigger import start_run
from job_scout.sources.models import JobPosting, ParseFailure


def add_source(db: psycopg.Connection, name: str = "demo") -> tuple[int, int]:
    """Create a source and a run for it; return (source_id, run_id)."""
    row = db.execute(
        "INSERT INTO sources (name, kind, method, base_url) "
        "VALUES (%s, 'job_board', 'api', 'https://x.test') RETURNING id",
        (name,),
    ).fetchone()
    assert row is not None
    run_id = start_run(db, row[0])
    assert run_id is not None
    return row[0], run_id


def posting(url: str | None = "https://x.test/jobs/1", company: str = "Acme") -> JobPosting:
    return JobPosting(
        company_name=company,
        title="Python Developer",
        description="Build things.\n\nShip them.",
        url=url,
        location="Berlin",
        work_mode="remote",
        employment_type="full_time",
        posted_at=datetime(2026, 12, 3, 8, 0, tzinfo=UTC),
        raw={"slug": "python-developer", "description": "<p>Build things.</p>"},
    )


def count_jobs(db: psycopg.Connection) -> int:
    row = db.execute("SELECT count(*) FROM jobs").fetchone()
    assert row is not None
    return row[0]


def count_companies(db: psycopg.Connection) -> int:
    row = db.execute("SELECT count(*) FROM companies").fetchone()
    assert row is not None
    return row[0]


def test_find_or_create_company_creates_it(db: psycopg.Connection) -> None:
    company_id = find_or_create_company(db, "Acme")
    row = db.execute("SELECT name FROM companies WHERE id = %s", (company_id,)).fetchone()
    assert row == ("Acme",)


def test_find_or_create_company_ignores_case_and_does_not_duplicate(
    db: psycopg.Connection,
) -> None:
    first = find_or_create_company(db, "Acme")
    second = find_or_create_company(db, "ACME")
    assert first == second
    assert count_companies(db) == 1


def test_save_posting_stores_every_field(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    assert save_posting(db, posting(), source_id, run_id) is True

    row = db.execute(
        """
        SELECT c.name, j.source_id, j.source_run_id, j.url, j.title, j.location, j.work_mode,
               j.employment_type, j.description, j.raw, j.posted_at, j.status,
               j.description_hash
        FROM jobs j JOIN companies c ON c.id = j.company_id
        """
    ).fetchone()
    assert row == (
        "Acme",
        source_id,
        run_id,
        "https://x.test/jobs/1",
        "Python Developer",
        "Berlin",
        "remote",
        "full_time",
        "Build things.\n\nShip them.",
        {"slug": "python-developer", "description": "<p>Build things.</p>"},
        datetime(2026, 12, 3, 8, 0, tzinfo=UTC),
        "new",
        None,  # the dedupe step fills this in later
    )


def test_save_posting_skips_a_url_that_is_already_saved(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    assert save_posting(db, posting(), source_id, run_id) is True
    assert save_posting(db, posting(), source_id, run_id) is False

    assert count_jobs(db) == 1


def test_save_posting_shares_one_company_between_jobs(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    save_posting(db, posting(url="https://x.test/jobs/1"), source_id, run_id)
    save_posting(db, posting(url="https://x.test/jobs/2", company="acme"), source_id, run_id)

    assert count_jobs(db) == 2
    assert count_companies(db) == 1


def test_save_failure_marks_the_job_extraction_failed_and_keeps_the_raw(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    raw = {"url": "https://x.test/jobs/9", "title": "No description here"}

    assert save_failure(
        db, ParseFailure(raw=raw, reason="description: Field required"), source_id, run_id
    )

    row = db.execute(
        "SELECT status, extraction_attempts, last_error, url, title, company_id, description, raw "
        "FROM jobs"
    ).fetchone()
    assert row == (
        "extraction_failed",
        1,
        "description: Field required",
        "https://x.test/jobs/9",
        "No description here",
        None,
        None,
        raw,
    )


def test_save_failure_skips_a_url_that_is_already_saved(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)
    failure = ParseFailure(raw={"url": "https://x.test/jobs/9"}, reason="title: Field required")

    assert save_failure(db, failure, source_id, run_id) is True
    assert save_failure(db, failure, source_id, run_id) is False

    assert count_jobs(db) == 1


def test_save_failure_accepts_a_raw_item_that_is_not_an_object(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    assert save_failure(
        db, ParseFailure(raw="oops", reason="not a valid posting"), source_id, run_id
    )

    row = db.execute("SELECT url, title, raw, status FROM jobs").fetchone()
    assert row == (None, None, "oops", "extraction_failed")


def source_urls(db: psycopg.Connection) -> list[dict]:
    return [found[0] for found in db.execute("SELECT source_urls FROM jobs ORDER BY id")]


def test_save_posting_records_where_it_was_found(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    save_posting(db, posting(), source_id, run_id)

    assert source_urls(db) == [{"demo": "https://x.test/jobs/1"}]


def test_save_posting_keys_the_link_by_the_name_of_its_source(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db, name="himalayas")

    save_posting(db, posting(), source_id, run_id)

    assert source_urls(db) == [{"himalayas": "https://x.test/jobs/1"}]


def test_save_posting_without_a_link_has_no_source_urls(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    save_posting(db, posting(url=None), source_id, run_id)

    assert source_urls(db) == [{}]


def test_a_skipped_duplicate_leaves_the_saved_source_urls_alone(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)
    save_posting(db, posting(), source_id, run_id)
    other_id, other_run = add_source(db, name="other")

    assert save_posting(db, posting(), other_id, other_run) is False

    assert source_urls(db) == [{"demo": "https://x.test/jobs/1"}]


def test_save_failure_records_where_it_was_found(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)
    failure = ParseFailure(raw={"url": "https://x.test/jobs/9"}, reason="title: Field required")

    save_failure(db, failure, source_id, run_id)

    assert source_urls(db) == [{"demo": "https://x.test/jobs/9"}]


@pytest.mark.parametrize("raw", [{"title": "no link"}, {"url": 5}, "oops"])
def test_save_failure_without_a_usable_link_has_no_source_urls(
    db: psycopg.Connection, raw: object
) -> None:
    source_id, run_id = add_source(db)

    save_failure(db, ParseFailure(raw=raw, reason="broken"), source_id, run_id)

    assert source_urls(db) == [{}]


def fail_first(db: psycopg.Connection, source_id: int, run_id: int, url: str) -> int:
    """Save a failed extraction for this URL and return its job id."""
    failure = ParseFailure(raw={"url": url, "title": "T"}, reason="description: Field required")
    assert save_failure(db, failure, source_id, run_id) is True
    row = db.execute("SELECT id FROM jobs WHERE url = %s", (url,)).fetchone()
    assert row is not None
    return row[0]


def test_a_posting_that_now_reads_well_repairs_the_failed_job_with_the_same_id(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    url = "https://x.test/jobs/1"
    job_id = fail_first(db, source_id, run_id, url)

    assert save_posting(db, posting(url=url), source_id, run_id) is True

    assert count_jobs(db) == 1
    row = db.execute(
        "SELECT id, status, last_error, title, description, company_id, location, work_mode, "
        "employment_type, posted_at, raw FROM jobs"
    ).fetchone()
    assert row is not None
    assert row[:5] == (job_id, "new", None, "Python Developer", "Build things.\n\nShip them.")
    assert row[5] is not None  # now has a company
    assert row[6:10] == ("Berlin", "remote", "full_time", datetime(2026, 12, 3, 8, tzinfo=UTC))
    assert row[10] == posting().raw  # the good payload replaces the failed one


def test_repairing_a_failed_job_keeps_the_links_of_every_source_that_found_it(
    db: psycopg.Connection,
) -> None:
    first_source, first_run = add_source(db, "first")
    second_source, second_run = add_source(db, "second")
    url = "https://x.test/jobs/1"
    fail_first(db, first_source, first_run, url)

    save_posting(db, posting(url=url), second_source, second_run)

    row = db.execute("SELECT source_id, source_run_id, source_urls FROM jobs").fetchone()
    assert row == (second_source, second_run, {"first": url, "second": url})


def test_repairing_a_failed_job_makes_it_visible_to_dedupe(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)
    fail_first(db, source_id, run_id, "https://x.test/jobs/1")

    save_posting(db, posting(url="https://x.test/jobs/1"), source_id, run_id)

    row = db.execute(
        "SELECT count(*) FROM jobs WHERE status = 'new' AND description_hash IS NULL "
        "AND company_id IS NOT NULL AND description IS NOT NULL"
    ).fetchone()
    assert row == (1,)


def test_a_job_that_moved_on_is_never_overwritten_by_a_later_posting(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    url = "https://x.test/jobs/1"
    save_posting(db, posting(url=url), source_id, run_id)
    db.execute("UPDATE jobs SET status = 'applied', title = 'My edit' WHERE url = %s", (url,))

    assert save_posting(db, posting(url=url), source_id, run_id) is False

    assert db.execute("SELECT status, title FROM jobs").fetchone() == ("applied", "My edit")


def test_a_second_failure_for_the_same_url_changes_nothing(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)
    url = "https://x.test/jobs/1"
    fail_first(db, source_id, run_id, url)

    again = ParseFailure(raw={"url": url}, reason="another reason")
    assert save_failure(db, again, source_id, run_id) is False

    assert db.execute("SELECT last_error FROM jobs").fetchone() == ("description: Field required",)


# ---- staging: job_fetches and job_listings ---------------------------------------------------

URL = "https://x.test/jobs/1"
FETCHES_SQL = (
    "SELECT source_run_id, job_id, raw, extraction_status, extraction_attempts, last_error, url "
    "FROM job_fetches ORDER BY id"
)


def add_finished_run(db: psycopg.Connection, source_id: int) -> int:
    """A second run of the source. It is finished, so it does not clash with the open one."""
    row = db.execute(
        "INSERT INTO source_runs (source_id, finished_at) VALUES (%s, now()) RETURNING id",
        (source_id,),
    ).fetchone()
    assert row is not None
    return row[0]


def fetches(db: psycopg.Connection) -> list[tuple]:
    return db.execute(FETCHES_SQL).fetchall()


def job_id_of(db: psycopg.Connection, url: str) -> int:
    row = db.execute("SELECT id FROM jobs WHERE url = %s", (url,)).fetchone()
    assert row is not None
    return row[0]


def count_listings(db: psycopg.Connection) -> int:
    row = db.execute("SELECT count(*) FROM job_listings").fetchone()
    assert row is not None
    return row[0]


def test_save_posting_stages_the_raw_payload_linked_to_its_job(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    save_posting(db, posting(), source_id, run_id)

    assert fetches(db) == [
        (run_id, job_id_of(db, URL), posting().raw, "done", 0, None, URL),
    ]


def test_save_posting_lists_the_job_on_its_source(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    save_posting(db, posting(), source_id, run_id)

    row = db.execute(
        "SELECT source_id, job_id, listing_url, first_seen <= last_seen FROM job_listings"
    ).fetchone()
    assert row == (source_id, job_id_of(db, URL), URL, True)


def test_seeing_a_posting_again_updates_its_fetch_instead_of_adding_one(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    save_posting(db, posting(), source_id, run_id)
    db.execute("UPDATE job_fetches SET fetched_at = now() - interval '2 days'")
    old_fetched_at = db.execute("SELECT fetched_at FROM job_fetches").fetchone()
    later_run = add_finished_run(db, source_id)
    changed = posting().model_copy(update={"raw": {"slug": "python-developer", "edited": True}})

    assert save_posting(db, changed, source_id, later_run) is False  # the job is not new

    [row] = fetches(db)
    assert row == (later_run, job_id_of(db, URL), changed.raw, "done", 0, None, URL)
    new_fetched_at = db.execute("SELECT fetched_at FROM job_fetches").fetchone()
    assert old_fetched_at is not None
    assert new_fetched_at is not None
    assert new_fetched_at[0] > old_fetched_at[0]
    assert count_jobs(db) == 1


def test_seeing_a_posting_again_moves_last_seen_and_keeps_first_seen(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    save_posting(db, posting(), source_id, run_id)
    db.execute(
        "UPDATE job_listings SET first_seen = now() - interval '3 days', "
        "last_seen = now() - interval '2 days'"
    )
    before = db.execute("SELECT first_seen, last_seen FROM job_listings").fetchone()

    save_posting(db, posting(), source_id, run_id)

    after = db.execute("SELECT first_seen, last_seen FROM job_listings").fetchone()
    assert before is not None
    assert after is not None
    assert after[0] == before[0]
    assert after[1] > before[1]
    assert count_listings(db) == 1


def test_a_posting_without_a_link_is_staged_without_a_url_and_not_listed(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)

    save_posting(db, posting(url=None), source_id, run_id)
    save_posting(db, posting(url=None), source_id, run_id)  # no link: cannot be recognised

    rows = fetches(db)
    assert [(row[3], row[6]) for row in rows] == [("done", None), ("done", None)]
    assert all(row[1] is not None for row in rows)  # each is linked to the job it made
    assert count_jobs(db) == 2
    assert count_listings(db) == 0


def test_save_failure_stages_a_failed_fetch_linked_to_no_job(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)
    raw = {"url": URL, "title": "No description here"}

    save_failure(db, ParseFailure(raw=raw, reason="description: Field required"), source_id, run_id)

    assert fetches(db) == [
        (run_id, None, raw, "failed", 1, "description: Field required", URL),
    ]
    assert count_listings(db) == 0
    assert count_jobs(db) == 1  # the placeholder job is still written, for now


def test_each_failed_read_of_the_same_link_counts_one_more_attempt(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    later_run = add_finished_run(db, source_id)
    raw = {"url": URL}

    save_failure(db, ParseFailure(raw=raw, reason="first reason"), source_id, run_id)
    second = ParseFailure(raw=raw, reason="second reason")
    # The placeholder job already exists, so nothing new is saved: only the fetch moves on.
    assert save_failure(db, second, source_id, later_run) is False

    assert fetches(db) == [(later_run, None, raw, "failed", 2, "second reason", URL)]


def test_a_failed_read_never_downgrades_a_posting_that_was_read(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)
    save_posting(db, posting(), source_id, run_id)
    before = fetches(db)

    save_failure(db, ParseFailure(raw={"url": URL}, reason="late failure"), source_id, run_id)

    assert fetches(db) == before


def test_a_failed_posting_that_now_reads_well_makes_the_same_fetch_done(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    save_failure(db, ParseFailure(raw={"url": URL}, reason="oops"), source_id, run_id)
    placeholder_id = job_id_of(db, URL)

    assert save_posting(db, posting(), source_id, run_id) is True  # the placeholder is repaired

    # One row, now done and linked to the repaired job; the failed attempt stays counted.
    assert fetches(db) == [(run_id, placeholder_id, posting().raw, "done", 1, None, URL)]


@pytest.mark.parametrize(
    "raw", [{"title": "no link at all"}, "oops"], ids=["object without a url", "not an object"]
)
def test_a_failure_without_a_link_is_staged_without_a_url(
    db: psycopg.Connection, raw: object
) -> None:
    source_id, run_id = add_source(db)

    save_failure(db, ParseFailure(raw=raw, reason="unreadable"), source_id, run_id)

    assert fetches(db) == [(run_id, None, raw, "failed", 1, "unreadable", None)]
