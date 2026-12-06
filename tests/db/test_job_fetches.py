"""The database rules of the two new job tables: job_fetches (staging) and job_listings.

Each rule gets a test that tries to insert bad data and expects the database to refuse it with
the exact error, and a test that valid data of the same kind is accepted, so a rule that is too
strict is caught too.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

# ---- helpers -------------------------------------------------------------------------------


def rejects(db: psycopg.Connection, error: type[psycopg.Error], sql: str, params: Any = ()) -> None:
    """Run a statement that the database must refuse, without poisoning the transaction."""
    db.execute("SELECT 1")
    with pytest.raises(error), db.transaction():
        db.execute(sql, params)


def one(db: psycopg.Connection, sql: str, params: Any = ()) -> Any:
    row = db.execute(sql, params).fetchone()
    assert row is not None
    return row[0]


def add_source(db: psycopg.Connection) -> int:
    return one(
        db,
        "INSERT INTO sources (name, kind, method, base_url) "
        "VALUES (%s, 'job_board', 'api', 'https://x.test') RETURNING id",
        (f"source-{uuid4().hex[:8]}",),
    )


def add_run(db: psycopg.Connection, source_id: int) -> int:
    return one(db, "INSERT INTO source_runs (source_id) VALUES (%s) RETURNING id", (source_id,))


def add_job(db: psycopg.Connection, source_id: int) -> int:
    company_id = one(
        db, "INSERT INTO companies (name) VALUES (%s) RETURNING id", (f"co-{uuid4().hex[:8]}",)
    )
    return one(
        db,
        "INSERT INTO jobs (source_id, company_id, title, description) "
        "VALUES (%s, %s, 'Python Developer', 'Build things.') RETURNING id",
        (source_id, company_id),
    )


FETCH_SQL = """
    INSERT INTO job_fetches (source_run_id, job_id, url, raw, extraction_status)
    VALUES (%(source_run_id)s, %(job_id)s, %(url)s, %(raw)s, %(extraction_status)s)
    RETURNING id
"""


def fetch_values(**changes: Any) -> dict[str, Any]:
    """A valid fetch: pasted by hand, not read yet. Pass changes to break one rule."""
    base = {
        "source_run_id": None,
        "job_id": None,
        "url": f"https://board.test/{uuid4().hex}",
        "raw": Jsonb({"title": "Python Developer"}),
        "extraction_status": "pending",
    }
    return base | changes


LISTING_SQL = """
    INSERT INTO job_listings (source_id, job_id, listing_url, first_seen, last_seen)
    VALUES (%(source_id)s, %(job_id)s, %(listing_url)s, %(first_seen)s, %(last_seen)s)
    RETURNING id
"""


def listing_values(db: psycopg.Connection, **changes: Any) -> dict[str, Any]:
    """A valid listing, on a fresh source and job. Pass changes to break one rule."""
    source_id = add_source(db)
    now = datetime.now(UTC)
    base = {
        "source_id": source_id,
        "job_id": add_job(db, source_id),
        "listing_url": f"https://board.test/{uuid4().hex}",
        "first_seen": now,
        "last_seen": now,
    }
    return base | changes


# ---- job_fetches ---------------------------------------------------------------------------


def test_a_new_fetch_is_pending_with_no_attempts_and_no_job(db: psycopg.Connection) -> None:
    fetch_id = one(db, FETCH_SQL, fetch_values())
    row = db.execute(
        "SELECT extraction_status, extraction_attempts, job_id, last_error, fetched_at "
        "FROM job_fetches WHERE id = %s",
        (fetch_id,),
    ).fetchone()
    assert row is not None
    assert row[:4] == ("pending", 0, None, None)
    assert row[4] is not None


def test_a_fetch_needs_its_raw_payload(db: psycopg.Connection) -> None:
    rejects(db, errors.NotNullViolation, FETCH_SQL, fetch_values(raw=None))


def test_fetch_urls_are_unique(db: psycopg.Connection) -> None:
    db.execute(FETCH_SQL, fetch_values(url="https://board.test/same"))
    rejects(db, errors.UniqueViolation, FETCH_SQL, fetch_values(url="https://board.test/same"))


def test_several_fetches_without_a_url_are_accepted(db: psycopg.Connection) -> None:
    db.execute(FETCH_SQL, fetch_values(url=None))
    db.execute(FETCH_SQL, fetch_values(url=None))


def test_a_fetch_refuses_an_unknown_extraction_status(db: psycopg.Connection) -> None:
    rejects(
        db,
        errors.InvalidTextRepresentation,
        FETCH_SQL,
        fetch_values(extraction_status="bogus"),
    )


@pytest.mark.parametrize("column", ["source_run_id", "job_id"])
def test_a_fetch_refuses_a_run_or_job_that_does_not_exist(
    db: psycopg.Connection, column: str
) -> None:
    rejects(db, errors.ForeignKeyViolation, FETCH_SQL, fetch_values(**{column: 999_999_999}))


@pytest.mark.parametrize("status", ["pending", "failed"])
def test_a_fetch_that_is_not_read_may_have_no_job(db: psycopg.Connection, status: str) -> None:
    db.execute(FETCH_SQL, fetch_values(extraction_status=status))


def test_a_fetch_that_was_read_must_have_a_job(db: psycopg.Connection) -> None:
    rejects(db, errors.CheckViolation, FETCH_SQL, fetch_values(extraction_status="done"))


def test_a_fetch_that_was_read_is_accepted_with_its_job(db: psycopg.Connection) -> None:
    job_id = add_job(db, add_source(db))
    db.execute(FETCH_SQL, fetch_values(extraction_status="done", job_id=job_id))


def test_several_fetches_can_point_at_one_job(db: psycopg.Connection) -> None:
    source_id = add_source(db)
    job_id = add_job(db, source_id)
    run_id = add_run(db, source_id)
    db.execute(FETCH_SQL, fetch_values(job_id=job_id, source_run_id=run_id))
    db.execute(FETCH_SQL, fetch_values(job_id=job_id, source_run_id=run_id))


def test_a_job_with_fetches_cannot_be_deleted(db: psycopg.Connection) -> None:
    job_id = add_job(db, add_source(db))
    db.execute(FETCH_SQL, fetch_values(job_id=job_id))
    rejects(db, errors.ForeignKeyViolation, "DELETE FROM jobs WHERE id = %s", (job_id,))


def test_a_run_with_fetches_cannot_be_deleted(db: psycopg.Connection) -> None:
    run_id = add_run(db, add_source(db))
    db.execute(FETCH_SQL, fetch_values(source_run_id=run_id))
    rejects(db, errors.ForeignKeyViolation, "DELETE FROM source_runs WHERE id = %s", (run_id,))


# ---- job_listings --------------------------------------------------------------------------


def test_a_valid_listing_is_accepted(db: psycopg.Connection) -> None:
    db.execute(LISTING_SQL, listing_values(db))


@pytest.mark.parametrize("column", ["source_id", "job_id", "listing_url"])
def test_a_listing_needs_a_source_a_job_and_a_link(db: psycopg.Connection, column: str) -> None:
    rejects(db, errors.NotNullViolation, LISTING_SQL, listing_values(db, **{column: None}))


@pytest.mark.parametrize("column", ["source_id", "job_id"])
def test_a_listing_refuses_a_source_or_job_that_does_not_exist(
    db: psycopg.Connection, column: str
) -> None:
    rejects(
        db, errors.ForeignKeyViolation, LISTING_SQL, listing_values(db, **{column: 999_999_999})
    )


def test_the_same_link_cannot_be_listed_twice_on_one_source(db: psycopg.Connection) -> None:
    first = listing_values(db, listing_url="https://board.test/same")
    db.execute(LISTING_SQL, first)
    second = listing_values(db, listing_url="https://board.test/same", source_id=first["source_id"])
    rejects(db, errors.UniqueViolation, LISTING_SQL, second)


def test_the_same_link_may_be_listed_on_two_sources(db: psycopg.Connection) -> None:
    db.execute(LISTING_SQL, listing_values(db, listing_url="https://board.test/same"))
    db.execute(LISTING_SQL, listing_values(db, listing_url="https://board.test/same"))


def test_one_job_can_be_listed_on_many_sources(db: psycopg.Connection) -> None:
    first = listing_values(db)
    db.execute(LISTING_SQL, first)
    other_source = add_source(db)
    db.execute(LISTING_SQL, listing_values(db, job_id=first["job_id"], source_id=other_source))


def test_a_listing_cannot_be_last_seen_before_it_was_first_seen(db: psycopg.Connection) -> None:
    now = datetime.now(UTC)
    values = listing_values(db, first_seen=now, last_seen=now - timedelta(hours=1))
    rejects(db, errors.CheckViolation, LISTING_SQL, values)


def test_a_new_listing_is_seen_for_the_first_time_now(db: psycopg.Connection) -> None:
    values = listing_values(db)
    row = db.execute(
        "INSERT INTO job_listings (source_id, job_id, listing_url) VALUES (%s, %s, %s) "
        "RETURNING first_seen, last_seen",
        (values["source_id"], values["job_id"], values["listing_url"]),
    ).fetchone()
    assert row is not None
    assert row[0] is not None
    assert row[0] <= row[1]


def test_deleting_a_job_removes_its_listings(db: psycopg.Connection) -> None:
    values = listing_values(db)
    db.execute(LISTING_SQL, values)
    db.execute("DELETE FROM jobs WHERE id = %s", (values["job_id"],))
    assert one(db, "SELECT count(*) FROM job_listings WHERE job_id = %s", (values["job_id"],)) == 0
