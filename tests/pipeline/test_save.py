from datetime import UTC, datetime

import psycopg
import pytest

from job_scout.pipeline.dedupe import description_hash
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
        SELECT c.name, j.apply_url, j.title, j.location, j.work_mode, j.employment_type,
               j.description, j.description_hash, j.posted_at, j.status
        FROM jobs j JOIN companies c ON c.id = j.company_id
        """
    ).fetchone()
    assert row == (
        "Acme",
        "https://x.test/jobs/1",
        "Python Developer",
        "Berlin",
        "remote",
        "full_time",
        "Build things.\n\nShip them.",
        description_hash("Build things.\n\nShip them."),
        datetime(2026, 12, 3, 8, 0, tzinfo=UTC),
        "new",
    )


def test_save_posting_skips_a_url_that_is_already_saved(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    assert save_posting(db, posting(), source_id, run_id) is True
    assert save_posting(db, posting(), source_id, run_id) is False

    assert count_jobs(db) == 1


def test_save_posting_shares_one_company_between_jobs(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    other_text = posting(url="https://x.test/jobs/2", company="acme").model_copy(
        update={"description": "A different job."}
    )

    save_posting(db, posting(url="https://x.test/jobs/1"), source_id, run_id)
    save_posting(db, other_text, source_id, run_id)

    assert count_jobs(db) == 2
    assert count_companies(db) == 1


def test_a_new_posting_without_a_link_is_saved_with_no_apply_url(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)

    assert save_posting(db, posting(url=None), source_id, run_id) is True

    assert db.execute("SELECT apply_url FROM jobs").fetchall() == [(None,)]


def test_a_job_that_moved_on_is_never_overwritten_by_a_later_posting(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    url = "https://x.test/jobs/1"
    save_posting(db, posting(url=url), source_id, run_id)
    db.execute("UPDATE jobs SET status = 'applied', title = 'My edit' WHERE apply_url = %s", (url,))

    assert save_posting(db, posting(url=url), source_id, run_id) is False

    assert db.execute("SELECT status, title FROM jobs").fetchone() == ("applied", "My edit")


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
    row = db.execute("SELECT id FROM jobs WHERE apply_url = %s", (url,)).fetchone()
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
    other_text = posting(url=None).model_copy(update={"description": "A different job."})

    save_posting(db, posting(url=None), source_id, run_id)
    save_posting(db, other_text, source_id, run_id)

    rows = fetches(db)
    assert [(row[3], row[6]) for row in rows] == [("done", None), ("done", None)]
    assert all(row[1] is not None for row in rows)  # each is linked to the job it made
    assert count_jobs(db) == 2
    assert count_listings(db) == 0


def test_a_posting_without_a_link_is_still_recognised_by_its_text(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)

    assert save_posting(db, posting(url=None), source_id, run_id) is True
    assert save_posting(db, posting(url=None), source_id, run_id) is False

    assert count_jobs(db) == 1
    assert [row[1] for row in fetches(db)] == [
        job_id for (job_id,) in db.execute("SELECT id FROM jobs")
    ] * 2


def test_save_failure_stages_a_failed_fetch_linked_to_no_job(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)
    raw = {"url": URL, "title": "No description here"}

    save_failure(db, ParseFailure(raw=raw, reason="description: Field required"), run_id)

    assert fetches(db) == [
        (run_id, None, raw, "failed", 1, "description: Field required", URL),
    ]
    assert count_listings(db) == 0
    assert count_jobs(db) == 0  # an unreadable posting is not a job


def test_each_failed_read_of_the_same_link_counts_one_more_attempt(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    later_run = add_finished_run(db, source_id)
    raw = {"url": URL}

    save_failure(db, ParseFailure(raw=raw, reason="first reason"), run_id)
    save_failure(db, ParseFailure(raw=raw, reason="second reason"), later_run)

    assert fetches(db) == [(later_run, None, raw, "failed", 2, "second reason", URL)]


def test_a_failed_read_never_downgrades_a_posting_that_was_read(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)
    save_posting(db, posting(), source_id, run_id)
    before = fetches(db)

    save_failure(db, ParseFailure(raw={"url": URL}, reason="late failure"), run_id)

    assert fetches(db) == before


def test_a_failed_posting_that_now_reads_well_becomes_a_new_job_and_its_fetch_done(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    save_failure(db, ParseFailure(raw={"url": URL}, reason="oops"), run_id)
    assert count_jobs(db) == 0

    assert save_posting(db, posting(), source_id, run_id) is True

    # One row, now done and linked to the new job; the failed attempt stays counted.
    assert fetches(db) == [(run_id, job_id_of(db, URL), posting().raw, "done", 1, None, URL)]
    row = db.execute("SELECT status, description_hash, company_id FROM jobs").fetchone()
    assert row == (
        "new",
        description_hash(posting().description),
        find_or_create_company(db, "Acme"),
    )


@pytest.mark.parametrize(
    "raw",
    [{"title": "no link at all"}, {"url": 5}, "oops"],
    ids=["object without a url", "url that is not text", "not an object"],
)
def test_a_failure_without_a_usable_link_is_staged_without_a_url(
    db: psycopg.Connection, raw: object
) -> None:
    _, run_id = add_source(db)

    save_failure(db, ParseFailure(raw=raw, reason="unreadable"), run_id)
    assert count_jobs(db) == 0

    assert fetches(db) == [(run_id, None, raw, "failed", 1, "unreadable", None)]


# ---- the same job seen twice -----------------------------------------------------------------


def other_board(db: psycopg.Connection) -> tuple[int, int]:
    return add_source(db, name="other")


def test_the_same_text_from_another_board_is_one_job_with_two_listings(
    db: psycopg.Connection,
) -> None:
    first_source, first_run = add_source(db)
    second_source, second_run = other_board(db)

    assert save_posting(db, posting(url=URL), first_source, first_run) is True
    assert save_posting(db, posting(url="https://other.test/9"), second_source, second_run) is False

    assert count_jobs(db) == 1
    job_id = job_id_of(db, URL)
    # The first board's page stays the job's link, and the second page is only a fetch.
    assert db.execute(
        "SELECT url, job_id, extraction_status FROM job_fetches ORDER BY id"
    ).fetchall() == [
        (URL, job_id, "done"),
        ("https://other.test/9", job_id, "done"),
    ]
    assert db.execute("SELECT source_id, listing_url FROM job_listings ORDER BY id").fetchall() == [
        (first_source, URL),
        (second_source, "https://other.test/9"),
    ]


def test_a_copy_that_differs_only_in_case_and_punctuation_is_the_same_job(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    copy = posting(url="https://other.test/9").model_copy(
        update={"description": "BUILD things -- ship them!"}
    )

    save_posting(db, posting(), source_id, run_id)
    assert save_posting(db, copy, source_id, run_id) is False

    assert count_jobs(db) == 1


@pytest.mark.parametrize("location", ["berlin", " Berlin "])
def test_the_place_is_compared_without_case_or_edge_spaces(
    db: psycopg.Connection, location: str
) -> None:
    source_id, run_id = add_source(db)
    copy = posting(url="https://other.test/9").model_copy(update={"location": location})

    save_posting(db, posting(), source_id, run_id)
    assert save_posting(db, copy, source_id, run_id) is False

    assert count_jobs(db) == 1


@pytest.mark.parametrize("location", ["Munich", "Berlin, Germany", None])
def test_the_same_text_in_another_place_is_another_job(
    db: psycopg.Connection, location: str | None
) -> None:
    source_id, run_id = add_source(db)
    elsewhere = posting(url="https://other.test/9").model_copy(update={"location": location})

    save_posting(db, posting(), source_id, run_id)
    assert save_posting(db, elsewhere, source_id, run_id) is True

    assert count_jobs(db) == 2


def test_the_same_text_at_another_company_is_another_job(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)

    save_posting(db, posting(), source_id, run_id)
    assert save_posting(db, posting(url="https://other.test/9", company="Beta"), source_id, run_id)

    assert count_jobs(db) == 2


def test_a_known_link_with_new_text_stays_the_job_it_was(db: psycopg.Connection) -> None:
    source_id, run_id = add_source(db)
    edited = posting().model_copy(update={"description": "A completely different text."})

    save_posting(db, posting(), source_id, run_id)
    assert save_posting(db, edited, source_id, run_id) is False

    assert db.execute("SELECT description FROM jobs").fetchall() == [
        ("Build things.\n\nShip them.",)
    ]
    assert count_jobs(db) == 1


def test_the_same_job_with_tracking_parameters_is_one_job_with_one_link(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)

    first = save_posting(
        db, posting("https://x.test/jobs/1?utm_source=linkedin"), source_id, run_id
    )
    second = save_posting(
        db, posting("https://x.test/jobs/1/?utm_source=indeed#top"), source_id, run_id
    )

    assert (first, second) == (True, False)
    assert db.execute("SELECT apply_url FROM jobs").fetchall() == [("https://x.test/jobs/1",)]


def test_a_failed_read_is_staged_under_the_cleaned_link_so_a_good_read_finds_it(
    db: psycopg.Connection,
) -> None:
    source_id, run_id = add_source(db)
    raw = {"url": "https://x.test/jobs/1?utm_source=a"}
    save_failure(db, ParseFailure(raw=raw, reason="description: Field required"), run_id)

    save_posting(db, posting("https://x.test/jobs/1"), source_id, run_id)

    assert db.execute("SELECT url, extraction_status FROM job_fetches").fetchall() == [
        ("https://x.test/jobs/1", "done")
    ]
