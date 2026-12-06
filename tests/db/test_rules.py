"""The database rules of the tables the pipeline writes to.

Each rule gets a test that tries to insert bad data and expects the database to refuse it
with the exact error, and a test that valid data of the same kind is accepted, so a rule
that is too strict is caught too. Tables: companies, sources, source_runs, jobs. The other
tables get their tests when the code starts writing to them.

Also tested elsewhere: `error` and `error_type` must be given together (test_trigger.py).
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
    # A statement makes sure a transaction is open, so the block below is a savepoint and
    # the refused statement is rolled back alone instead of ending the whole test.
    db.execute("SELECT 1")
    with pytest.raises(error), db.transaction():
        db.execute(sql, params)


def unique_name(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


COMPANY_SQL = """
    INSERT INTO companies (name, company_type, stage, company_size, founded_year)
    VALUES (%(name)s, %(company_type)s, %(stage)s, %(company_size)s, %(founded_year)s)
    RETURNING id
"""


def company_values(**changes: Any) -> dict[str, Any]:
    base = {
        "name": unique_name("company"),
        "company_type": None,
        "stage": None,
        "company_size": None,
        "founded_year": None,
    }
    return base | changes


SOURCE_SQL = """
    INSERT INTO sources (name, kind, method, base_url, fetch_every)
    VALUES (%(name)s, %(kind)s, %(method)s, %(base_url)s, %(fetch_every)s)
    RETURNING id
"""


def source_values(**changes: Any) -> dict[str, Any]:
    base = {
        "name": unique_name("source"),
        "kind": "job_board",
        "method": "api",
        "base_url": "https://x.test",
        "fetch_every": timedelta(hours=6),
    }
    return base | changes


def add_source(db: psycopg.Connection) -> int:
    row = db.execute(SOURCE_SQL, source_values()).fetchone()
    assert row is not None
    return row[0]


def add_company(db: psycopg.Connection) -> int:
    row = db.execute(COMPANY_SQL, company_values()).fetchone()
    assert row is not None
    return row[0]


def add_run(db: psycopg.Connection, source_id: int, *, finished: bool = False) -> int:
    row = db.execute(
        "INSERT INTO source_runs (source_id, finished_at) VALUES (%s, %s) RETURNING id",
        (source_id, datetime.now(UTC) if finished else None),
    ).fetchone()
    assert row is not None
    return row[0]


JOB_SQL = """
    INSERT INTO jobs (source_id, source_run_id, company_id, url, title, description, status,
                      hours_min, hours_max, duplicate_of, work_mode, employment_type)
    VALUES (%(source_id)s, %(source_run_id)s, %(company_id)s, %(url)s, %(title)s,
            %(description)s, %(status)s, %(hours_min)s, %(hours_max)s, %(duplicate_of)s,
            %(work_mode)s, %(employment_type)s)
    RETURNING id
"""


def job_values(db: psycopg.Connection, **changes: Any) -> dict[str, Any]:
    """A valid job, on a fresh source and company. Pass changes to break one rule."""
    base = {
        "source_id": add_source(db),
        "source_run_id": None,
        "company_id": add_company(db),
        "url": f"https://x.test/{uuid4().hex}",
        "title": "Python Developer",
        "description": "Build things.",
        "status": "new",
        "hours_min": None,
        "hours_max": None,
        "duplicate_of": None,
        "work_mode": None,
        "employment_type": None,
    }
    return base | changes


def add_job(db: psycopg.Connection, **changes: Any) -> int:
    row = db.execute(JOB_SQL, job_values(db, **changes)).fetchone()
    assert row is not None
    return row[0]


# ---- companies -----------------------------------------------------------------------------


def test_a_company_needs_a_name(db: psycopg.Connection) -> None:
    rejects(db, errors.NotNullViolation, COMPANY_SQL, company_values(name=None))


@pytest.mark.parametrize("second", ["Acme", "acme", "ACME"])
def test_company_names_are_unique_ignoring_case(db: psycopg.Connection, second: str) -> None:
    db.execute(COMPANY_SQL, company_values(name="Acme"))
    rejects(db, errors.UniqueViolation, COMPANY_SQL, company_values(name=second))


def test_different_company_names_are_accepted(db: psycopg.Connection) -> None:
    db.execute(COMPANY_SQL, company_values(name="Acme"))
    db.execute(COMPANY_SQL, company_values(name="Acme Labs"))


@pytest.mark.parametrize("year", [999, 2101, -5])
def test_a_founded_year_outside_1000_to_2100_is_refused(db: psycopg.Connection, year: int) -> None:
    rejects(db, errors.CheckViolation, COMPANY_SQL, company_values(founded_year=year))


@pytest.mark.parametrize("year", [1000, 2100, 2019, None])
def test_a_founded_year_inside_1000_to_2100_or_unknown_is_accepted(
    db: psycopg.Connection, year: int | None
) -> None:
    db.execute(COMPANY_SQL, company_values(founded_year=year))


@pytest.mark.parametrize(
    ("stage", "company_type"),
    [
        ("seed", None),  # a stage means startup or scaleup, so the type must be set
        ("series_a", None),
        ("series_a", "corporate"),
        ("series_c_plus", "startup"),  # a startup is never a late-stage company
        ("seed", "scaleup"),  # a scaleup is never at the earliest stages
        ("pre_seed", "scaleup"),
        ("bootstrapped", "agency"),
        ("pre_seed", "nonprofit"),
        ("series_c_plus", "public_sector"),
    ],
)
def test_a_funding_stage_needs_a_matching_type(
    db: psycopg.Connection, stage: str, company_type: str | None
) -> None:
    rejects(
        db,
        errors.CheckViolation,
        COMPANY_SQL,
        company_values(stage=stage, company_type=company_type),
    )


@pytest.mark.parametrize(
    ("stage", "company_type"),
    [
        ("pre_seed", "startup"),
        ("seed", "startup"),
        ("series_a", "startup"),  # the middle stages fit both types
        ("series_b", "startup"),
        ("bootstrapped", "startup"),
        ("series_a", "scaleup"),
        ("series_b", "scaleup"),
        ("series_c_plus", "scaleup"),
        ("bootstrapped", "scaleup"),
        ("public", None),  # any company can be public
        ("public", "corporate"),
        (None, None),
        (None, "corporate"),
    ],
)
def test_valid_stage_and_type_combinations_are_accepted(
    db: psycopg.Connection, stage: str | None, company_type: str | None
) -> None:
    db.execute(COMPANY_SQL, company_values(stage=stage, company_type=company_type))


@pytest.mark.parametrize("column", ["company_type", "stage", "company_size"])
def test_a_company_enum_column_refuses_an_unknown_value(
    db: psycopg.Connection, column: str
) -> None:
    rejects(db, errors.InvalidTextRepresentation, COMPANY_SQL, company_values(**{column: "bogus"}))


def test_a_company_funding_defaults_to_an_empty_list_and_cannot_be_null(
    db: psycopg.Connection,
) -> None:
    row = db.execute(
        "INSERT INTO companies (name) VALUES (%s) RETURNING funding, created_at IS NOT NULL",
        (unique_name("company"),),
    ).fetchone()
    assert row == ([], True)
    rejects(
        db,
        errors.NotNullViolation,
        "INSERT INTO companies (name, funding) VALUES (%s, NULL)",
        (unique_name("company"),),
    )


def test_a_company_with_jobs_cannot_be_deleted(db: psycopg.Connection) -> None:
    job_id = add_job(db)
    row = db.execute("SELECT company_id FROM jobs WHERE id = %s", (job_id,)).fetchone()
    assert row is not None
    rejects(db, errors.ForeignKeyViolation, "DELETE FROM companies WHERE id = %s", (row[0],))


# ---- sources -------------------------------------------------------------------------------


@pytest.mark.parametrize("column", ["name", "kind", "method", "base_url", "fetch_every"])
def test_a_source_column_cannot_be_null(db: psycopg.Connection, column: str) -> None:
    rejects(db, errors.NotNullViolation, SOURCE_SQL, source_values(**{column: None}))


def test_source_names_are_unique(db: psycopg.Connection) -> None:
    db.execute(SOURCE_SQL, source_values(name="arbeitnow"))
    rejects(db, errors.UniqueViolation, SOURCE_SQL, source_values(name="arbeitnow"))


@pytest.mark.parametrize("column", ["kind", "method"])
def test_a_source_enum_column_refuses_an_unknown_value(db: psycopg.Connection, column: str) -> None:
    rejects(db, errors.InvalidTextRepresentation, SOURCE_SQL, source_values(**{column: "bogus"}))


@pytest.mark.parametrize(
    ("kind", "method"),
    [("job_board", "api"), ("news", "rss"), ("careers_page", "ats"), ("manual", "paste")],
)
def test_valid_source_kinds_and_methods_are_accepted(
    db: psycopg.Connection, kind: str, method: str
) -> None:
    db.execute(SOURCE_SQL, source_values(kind=kind, method=method))


def test_a_source_is_active_and_fetched_every_six_hours_by_default(
    db: psycopg.Connection,
) -> None:
    row = db.execute(
        "INSERT INTO sources (name, kind, method, base_url) "
        "VALUES (%s, 'job_board', 'api', 'https://x.test') RETURNING active, fetch_every",
        (unique_name("source"),),
    ).fetchone()
    assert row == (True, timedelta(hours=6))


def test_a_source_with_runs_cannot_be_deleted(db: psycopg.Connection) -> None:
    source_id = add_source(db)
    add_run(db, source_id)
    rejects(db, errors.ForeignKeyViolation, "DELETE FROM sources WHERE id = %s", (source_id,))


# ---- source_runs ---------------------------------------------------------------------------


def test_a_run_needs_a_source_that_exists(db: psycopg.Connection) -> None:
    rejects(
        db, errors.ForeignKeyViolation, "INSERT INTO source_runs (source_id) VALUES (%s)", (-1,)
    )


def test_a_run_needs_a_source(db: psycopg.Connection) -> None:
    rejects(db, errors.NotNullViolation, "INSERT INTO source_runs (source_id) VALUES (NULL)")


def test_a_run_refuses_an_unknown_error_type(db: psycopg.Connection) -> None:
    rejects(
        db,
        errors.InvalidTextRepresentation,
        "INSERT INTO source_runs (source_id, error, error_type) VALUES (%s, 'x', 'bogus')",
        (add_source(db),),
    )


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO source_runs (source_id, found) VALUES (%s, NULL)",
        "INSERT INTO source_runs (source_id, new) VALUES (%s, NULL)",
        "INSERT INTO source_runs (source_id, failed) VALUES (%s, NULL)",
    ],
    ids=["found", "new", "failed"],
)
def test_a_run_count_cannot_be_null(db: psycopg.Connection, sql: str) -> None:
    rejects(db, errors.NotNullViolation, sql, (add_source(db),))


def test_a_new_run_is_open_and_has_zero_counts(db: psycopg.Connection) -> None:
    run_id = add_run(db, add_source(db))
    row = db.execute(
        "SELECT started_at IS NOT NULL, finished_at, found, new, failed, error, error_type "
        "FROM source_runs WHERE id = %s",
        (run_id,),
    ).fetchone()
    assert row == (True, None, 0, 0, 0, None, None)


def test_a_source_cannot_have_two_open_runs(db: psycopg.Connection) -> None:
    source_id = add_source(db)
    add_run(db, source_id)
    rejects(
        db, errors.UniqueViolation, "INSERT INTO source_runs (source_id) VALUES (%s)", (source_id,)
    )


def test_a_source_can_have_one_open_run_next_to_finished_ones(db: psycopg.Connection) -> None:
    source_id = add_source(db)
    add_run(db, source_id, finished=True)
    add_run(db, source_id, finished=True)
    add_run(db, source_id)


def test_different_sources_can_each_have_an_open_run(db: psycopg.Connection) -> None:
    add_run(db, add_source(db))
    add_run(db, add_source(db))


# ---- jobs ----------------------------------------------------------------------------------


def test_a_job_needs_a_source(db: psycopg.Connection) -> None:
    rejects(db, errors.NotNullViolation, JOB_SQL, job_values(db, source_id=None))


@pytest.mark.parametrize("column", ["source_id", "company_id"])
def test_a_job_needs_a_source_and_company_that_exist(db: psycopg.Connection, column: str) -> None:
    rejects(db, errors.ForeignKeyViolation, JOB_SQL, job_values(db, **{column: -1}))


def test_job_urls_are_unique(db: psycopg.Connection) -> None:
    add_job(db, url="https://x.test/jobs/1")
    rejects(db, errors.UniqueViolation, JOB_SQL, job_values(db, url="https://x.test/jobs/1"))


def test_several_jobs_without_a_url_are_accepted(db: psycopg.Connection) -> None:
    add_job(db, url=None)
    add_job(db, url=None)


@pytest.mark.parametrize(
    ("hours_min", "hours_max"),
    [(0, None), (81, None), (None, 0), (None, 81), (-1, 20), (40, 20), (80, 79)],
)
def test_job_hours_outside_1_to_80_or_in_the_wrong_order_are_refused(
    db: psycopg.Connection, hours_min: int | None, hours_max: int | None
) -> None:
    rejects(
        db,
        errors.CheckViolation,
        JOB_SQL,
        job_values(db, hours_min=hours_min, hours_max=hours_max),
    )


@pytest.mark.parametrize(
    ("hours_min", "hours_max"),
    [(1, 80), (40, 40), (20, None), (None, 20), (None, None), (1, 1), (80, 80)],
)
def test_valid_job_hours_are_accepted(
    db: psycopg.Connection, hours_min: int | None, hours_max: int | None
) -> None:
    add_job(db, hours_min=hours_min, hours_max=hours_max)


def set_source_urls(db: psycopg.Connection, job_id: int, value: Any) -> None:
    """Try to store a value in source_urls. The value is sent as JSON, so any shape can be tried."""
    db.execute("UPDATE jobs SET source_urls = %s WHERE id = %s", (Jsonb(value), job_id))


def test_source_urls_start_as_an_empty_object(db: psycopg.Connection) -> None:
    job_id = add_job(db)
    row = db.execute("SELECT source_urls FROM jobs WHERE id = %s", (job_id,)).fetchone()
    assert row == ({},)


def test_source_urls_are_never_null(db: psycopg.Connection) -> None:
    job_id = add_job(db)
    rejects(
        db, errors.NotNullViolation, "UPDATE jobs SET source_urls = NULL WHERE id = %s", (job_id,)
    )


@pytest.mark.parametrize(
    "value",
    [{}, {"arbeitnow": "https://x.test/a"}, {"arbeitnow": "https://x.test/a", "himalayas": "b"}],
)
def test_source_urls_accept_an_object_of_text_values(db: psycopg.Connection, value: Any) -> None:
    set_source_urls(db, add_job(db), value)


@pytest.mark.parametrize(
    "value",
    [[], ["https://x.test/a"], "https://x.test/a", 1, None],
    ids=["empty list", "list", "text", "number", "json null"],
)
def test_source_urls_must_be_an_object(db: psycopg.Connection, value: Any) -> None:
    job_id = add_job(db)
    rejects(
        db,
        errors.CheckViolation,
        "UPDATE jobs SET source_urls = %s WHERE id = %s",
        (Jsonb(value), job_id),
    )


@pytest.mark.parametrize(
    "value",
    [{"a": 1}, {"a": None}, {"a": ["x"]}, {"a": {"b": "c"}}, {"a": "ok", "b": 2}],
    ids=["number", "null", "list", "object", "one bad value"],
)
def test_source_urls_values_must_be_text(db: psycopg.Connection, value: Any) -> None:
    job_id = add_job(db)
    rejects(
        db,
        errors.CheckViolation,
        "UPDATE jobs SET source_urls = %s WHERE id = %s",
        (Jsonb(value), job_id),
    )


def test_a_job_cannot_be_a_duplicate_of_itself(db: psycopg.Connection) -> None:
    job_id = add_job(db)
    rejects(db, errors.CheckViolation, "UPDATE jobs SET duplicate_of = id WHERE id = %s", (job_id,))


def test_a_job_can_only_duplicate_a_job_that_exists(db: psycopg.Connection) -> None:
    rejects(db, errors.ForeignKeyViolation, JOB_SQL, job_values(db, duplicate_of=-1))


def test_a_duplicate_points_at_the_first_job_and_forgets_it_if_that_is_deleted(
    db: psycopg.Connection,
) -> None:
    original = add_job(db)
    duplicate = add_job(db, duplicate_of=original)
    row = db.execute("SELECT duplicate_of FROM jobs WHERE id = %s", (duplicate,)).fetchone()
    assert row == (original,)

    db.execute("DELETE FROM jobs WHERE id = %s", (original,))

    row = db.execute("SELECT duplicate_of FROM jobs WHERE id = %s", (duplicate,)).fetchone()
    assert row == (None,)


@pytest.mark.parametrize("missing", ["company_id", "title", "description"])
@pytest.mark.parametrize("status", ["new", "classified", "reviewed", "applied", "archived"])
def test_a_job_that_counts_needs_a_company_title_and_description(
    db: psycopg.Connection, status: str, missing: str
) -> None:
    rejects(db, errors.CheckViolation, JOB_SQL, job_values(db, status=status, **{missing: None}))


def test_an_extraction_failed_job_may_miss_company_title_and_description(
    db: psycopg.Connection,
) -> None:
    add_job(db, status="extraction_failed", company_id=None, title=None, description=None)


def test_a_needs_text_job_may_miss_its_description(db: psycopg.Connection) -> None:
    add_job(db, status="needs_text", description=None)


@pytest.mark.parametrize("missing", ["company_id", "title"])
def test_a_needs_text_job_still_needs_a_company_and_title(
    db: psycopg.Connection, missing: str
) -> None:
    rejects(
        db, errors.CheckViolation, JOB_SQL, job_values(db, status="needs_text", **{missing: None})
    )


@pytest.mark.parametrize("column", ["work_mode", "employment_type", "status"])
def test_a_job_enum_column_refuses_an_unknown_value(db: psycopg.Connection, column: str) -> None:
    rejects(db, errors.InvalidTextRepresentation, JOB_SQL, job_values(db, **{column: "bogus"}))


def test_a_job_run_must_belong_to_the_jobs_source(db: psycopg.Connection) -> None:
    run_of_another_source = add_run(db, add_source(db))
    rejects(
        db,
        errors.ForeignKeyViolation,
        JOB_SQL,
        job_values(db, source_run_id=run_of_another_source),
    )


def test_a_job_can_use_a_run_of_its_own_source_or_no_run(db: psycopg.Connection) -> None:
    source_id = add_source(db)
    add_job(db, source_id=source_id, source_run_id=add_run(db, source_id))
    add_job(db, source_id=source_id, source_run_id=None)  # added by hand


def test_a_new_job_has_status_new_and_no_attempts(db: psycopg.Connection) -> None:
    row = db.execute(
        "INSERT INTO jobs (source_id, company_id, title, description) VALUES (%s, %s, 'T', 'D') "
        "RETURNING status, extraction_attempts, fetched_at IS NOT NULL, duplicate_of, last_error",
        (add_source(db), add_company(db)),
    ).fetchone()
    assert row == ("new", 0, True, None, None)
