"""Dedupe: the hash, and the whole ladder against a real test Postgres (needs pg_trgm)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from job_scout.pipeline.dedupe import dedupe_job, description_hash

TEXT = "We are looking for a Python developer. You will build APIs, and work in a small team!"


# ---- the hash --------------------------------------------------------------------------------


def test_hash_ignores_case_punctuation_and_spacing() -> None:
    other = "we are looking for a python developer  you will build apis and work in a small team"
    assert description_hash(TEXT) == description_hash(other)


def test_hash_ignores_line_breaks_and_list_dashes() -> None:
    assert description_hash("Build APIs\n\n- Python\n- SQL") == description_hash(
        "build apis python sql"
    )


def test_hash_differs_for_different_text() -> None:
    assert description_hash(TEXT) != description_hash(TEXT + " Remote work is possible.")


def test_hash_keeps_letters_outside_ascii() -> None:
    assert description_hash("Entwickler für Zürich") != description_hash("Entwickler fur Zurich")


def test_hash_of_text_with_only_punctuation_is_still_a_hash() -> None:
    assert description_hash("!!! ... ---") == description_hash("")


# ---- the step --------------------------------------------------------------------------------


def make_company(db: psycopg.Connection) -> int:
    row = db.execute(
        "INSERT INTO companies (name) VALUES (%s) RETURNING id", (f"Co {uuid4().hex}",)
    ).fetchone()
    assert row is not None
    return row[0]


def make_source(db: psycopg.Connection) -> int:
    row = db.execute(
        "INSERT INTO sources (name, kind, method, base_url) "
        "VALUES (%s, 'job_board', 'api', 'https://x.test') RETURNING id",
        (f"src-{uuid4().hex}",),
    ).fetchone()
    assert row is not None
    return row[0]


def make_job(
    db: psycopg.Connection,
    company_id: int,
    source_id: int,
    description: str = TEXT,
    *,
    title: str = "Developer",
    location: str | None = None,
    posted_at: datetime | None = None,
) -> int:
    row = db.execute(
        "INSERT INTO jobs (company_id, source_id, url, title, location, description, posted_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            company_id,
            source_id,
            f"https://x.test/{uuid4().hex}",
            title,
            location,
            description,
            posted_at,
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def duplicate_of(db: psycopg.Connection, job_id: int) -> int | None:
    row = db.execute("SELECT duplicate_of FROM jobs WHERE id = %s", (job_id,)).fetchone()
    assert row is not None
    return row[0]


def test_the_first_job_is_an_original_and_gets_its_hash(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    job = make_job(db, company, source)

    assert dedupe_job(db, job) is None

    stored = db.execute("SELECT description_hash FROM jobs WHERE id = %s", (job,)).fetchone()
    assert stored == (description_hash(TEXT),)


def test_the_same_text_at_the_same_company_is_a_duplicate_of_the_first(
    db: psycopg.Connection,
) -> None:
    company, source = make_company(db), make_source(db)
    first = make_job(db, company, source)
    second = make_job(db, company, source, TEXT.upper() + "  ")
    dedupe_job(db, first)

    assert dedupe_job(db, second) == first
    assert duplicate_of(db, second) == first


def test_a_third_copy_points_to_the_original_not_to_the_second_copy(
    db: psycopg.Connection,
) -> None:
    company, source = make_company(db), make_source(db)
    jobs = [make_job(db, company, source) for _ in range(3)]
    for job in jobs:
        dedupe_job(db, job)

    assert [duplicate_of(db, job) for job in jobs] == [None, jobs[0], jobs[0]]


def test_the_same_text_at_another_company_is_not_a_duplicate(db: psycopg.Connection) -> None:
    source = make_source(db)
    first = make_job(db, make_company(db), source)
    other = make_job(db, make_company(db), source)
    dedupe_job(db, first)

    assert dedupe_job(db, other) is None


def test_different_text_at_the_same_company_is_not_a_duplicate(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    first = make_job(db, company, source)
    other = make_job(db, company, source, "A completely different role in sales.")
    dedupe_job(db, first)

    assert dedupe_job(db, other) is None


def test_the_job_deduped_first_is_the_original_whatever_its_id(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    lower_id = make_job(db, company, source)
    higher_id = make_job(db, company, source)

    dedupe_job(db, higher_id)

    assert dedupe_job(db, lower_id) == higher_id


def test_deduping_a_job_twice_changes_nothing(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    first = make_job(db, company, source)
    second = make_job(db, company, source)
    dedupe_job(db, first)
    dedupe_job(db, second)

    assert dedupe_job(db, second) == first
    assert dedupe_job(db, first) is None


def test_a_job_without_a_description_cannot_be_deduped(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    failed = db.execute(
        "INSERT INTO jobs (company_id, source_id, url, status) "
        "VALUES (%s, %s, 'https://x.test/failed', 'extraction_failed') RETURNING id",
        (company, source),
    ).fetchone()
    assert failed is not None

    with pytest.raises(ValueError, match="no company or description"):
        dedupe_job(db, failed[0])
    with pytest.raises(ValueError, match="no company or description"):
        dedupe_job(db, 0)


# ---- near copies: similarity, title, time and location ----------------------------------------

LONG_TEXT = (
    "We are looking for an experienced Python developer to join our platform team in Berlin. "
    "You will design and build APIs, improve our data pipelines and review code with your "
    "colleagues. We work with PostgreSQL, Docker and AWS, and we ship to production every day. "
    "You bring several years of professional experience, good English and a love for clean "
    "code. We offer flexible hours, a learning budget and a friendly team. Send us your CV."
)
NEAR_COPY = LONG_TEXT + " Apply via the job board."
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def test_the_premise_of_the_near_copy_tests_holds(db: psycopg.Connection) -> None:
    row = db.execute("SELECT similarity(%s, %s)", (LONG_TEXT, NEAR_COPY)).fetchone()
    assert row is not None
    assert row[0] > 0.85


def test_a_near_copy_with_the_same_title_close_in_time_is_a_duplicate(
    db: psycopg.Connection,
) -> None:
    company, source = make_company(db), make_source(db)
    first = make_job(db, company, source, LONG_TEXT, title="Python Developer", posted_at=NOW)
    second = make_job(
        db,
        company,
        source,
        NEAR_COPY,
        title="Python Developer (m/f/d)",
        posted_at=NOW + timedelta(days=3),
    )
    dedupe_job(db, first)

    assert dedupe_job(db, second) == first


def test_a_near_copy_with_another_title_is_not_a_duplicate(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    first = make_job(db, company, source, LONG_TEXT, title="Python Developer", posted_at=NOW)
    other = make_job(db, company, source, NEAR_COPY, title="Data Engineer", posted_at=NOW)
    dedupe_job(db, first)

    assert dedupe_job(db, other) is None


def test_a_near_copy_posted_a_month_later_is_not_a_duplicate(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    first = make_job(db, company, source, LONG_TEXT, posted_at=NOW)
    later = make_job(db, company, source, NEAR_COPY, posted_at=NOW + timedelta(days=30))
    dedupe_job(db, first)

    assert dedupe_job(db, later) is None


def test_an_exact_copy_posted_a_month_later_is_still_a_duplicate(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    first = make_job(db, company, source, LONG_TEXT, posted_at=NOW)
    later = make_job(db, company, source, LONG_TEXT, posted_at=NOW + timedelta(days=30))
    dedupe_job(db, first)

    assert dedupe_job(db, later) == first


def test_the_same_text_in_another_city_is_not_a_duplicate(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    berlin = make_job(db, company, source, LONG_TEXT, location="Berlin", posted_at=NOW)
    exact = make_job(db, company, source, LONG_TEXT, location="Amsterdam", posted_at=NOW)
    near = make_job(db, company, source, NEAR_COPY, location="Amsterdam", posted_at=NOW)
    dedupe_job(db, berlin)

    assert dedupe_job(db, exact) is None  # an original of its own now
    assert dedupe_job(db, near) == exact  # same city as the Amsterdam original


def test_berlin_and_berlin_germany_are_the_same_place(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    first = make_job(db, company, source, LONG_TEXT, location="Berlin", posted_at=NOW)
    second = make_job(db, company, source, NEAR_COPY, location="Berlin, Germany", posted_at=NOW)
    dedupe_job(db, first)

    assert dedupe_job(db, second) == first


def test_a_different_text_with_the_same_title_is_not_a_duplicate(db: psycopg.Connection) -> None:
    company, source = make_company(db), make_source(db)
    first = make_job(db, company, source, LONG_TEXT, posted_at=NOW)
    other = make_job(
        db,
        company,
        source,
        "Join our sales team and grow our customer base across the DACH region. You enjoy "
        "calling people, closing deals and hitting targets. We pay a fixed salary and bonus.",
        posted_at=NOW,
    )
    dedupe_job(db, first)

    assert dedupe_job(db, other) is None
