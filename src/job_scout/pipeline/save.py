"""Save parsed postings, and the ones that could not be parsed, into the database.

Duplicates are stopped by the database (unique company name, unique job URL), not by
a separate check, so two workers can never both insert the same row. None of these
functions commit. The caller owns the transaction.
"""

from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from job_scout.sources.models import JobPosting, ParseFailure

# {source name: link} for the source that found the job, or {} when there is no link. The
# name is read in SQL, so saving a job needs no extra query. Takes the link, the source id
# and the link again, in that order.
_SOURCE_URLS_SQL = """coalesce(
    (SELECT jsonb_build_object(name, %s::text) FROM sources WHERE id = %s AND %s::text IS NOT NULL),
    '{}'::jsonb)"""


def _source_urls_params(url: str | None, source_id: int) -> tuple[str | None, int, str | None]:
    """The three values `_SOURCE_URLS_SQL` needs."""
    return url, source_id, url


def find_or_create_company(conn: psycopg.Connection, name: str) -> int:
    """Return the id of the company with this name, creating it if needed.

    Names are matched ignoring case, so "Acme" and "ACME" are the same company.
    """
    row = conn.execute(
        """
        INSERT INTO companies (name) VALUES (%s)
        ON CONFLICT (lower(name)) DO NOTHING
        RETURNING id
        """,
        (name,),
    ).fetchone()
    if row is None:  # it already existed; the insert did nothing and returned no row
        row = conn.execute(
            "SELECT id FROM companies WHERE lower(name) = lower(%s)", (name,)
        ).fetchone()
    assert row is not None  # the company either was inserted or already existed
    return row[0]


def save_posting(
    conn: psycopg.Connection, posting: JobPosting, source_id: int, run_id: int
) -> bool:
    """Save a posting as a new job, unless a job with the same URL already exists.

    A job saved earlier as `extraction_failed` is not a real job yet, only a reserved URL, so
    a posting that now reads well takes its place: the same row (same id) becomes a normal
    `new` job, and the links of the sources that found it are kept. Any other existing job
    is left alone. The database picks the winner when two workers do this at once.

    Returns:
        True if a new job was saved (or a failed one repaired), False if the URL was already
        known.
    """
    company_id = find_or_create_company(conn, posting.company_name)
    row = conn.execute(
        """
        INSERT INTO jobs (company_id, source_id, source_run_id, url, title, location,
                          work_mode, employment_type, description, raw, posted_at, source_urls)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, """
        + _SOURCE_URLS_SQL
        + """)
        ON CONFLICT (url) DO UPDATE
           SET company_id = EXCLUDED.company_id, source_id = EXCLUDED.source_id,
               source_run_id = EXCLUDED.source_run_id, title = EXCLUDED.title,
               location = EXCLUDED.location, work_mode = EXCLUDED.work_mode,
               employment_type = EXCLUDED.employment_type, description = EXCLUDED.description,
               raw = EXCLUDED.raw, posted_at = EXCLUDED.posted_at,
               source_urls = jobs.source_urls || EXCLUDED.source_urls,
               status = 'new', last_error = NULL
         WHERE jobs.status = 'extraction_failed'
        RETURNING id
        """,
        (
            company_id,
            source_id,
            run_id,
            posting.url,
            posting.title,
            posting.location,
            posting.work_mode,
            posting.employment_type,
            posting.description,
            Jsonb(posting.raw),
            posting.posted_at,
            *_source_urls_params(posting.url, source_id),
        ),
    ).fetchone()
    return row is not None


def save_failure(
    conn: psycopg.Connection, failure: ParseFailure, source_id: int, run_id: int
) -> bool:
    """Save a posting that could not be read, marked `extraction_failed` with its reason.

    The original data is kept in `raw`, so it can be retried later.

    Returns:
        True if saved, False if a job with the same URL already exists.
    """
    raw: Any = failure.raw
    url = raw.get("url") if isinstance(raw, dict) else None
    link = url if isinstance(url, str) else None
    title = raw.get("title") if isinstance(raw, dict) else None
    row = conn.execute(
        """
        INSERT INTO jobs (source_id, source_run_id, url, title, raw, status,
                          extraction_attempts, last_error, source_urls)
        VALUES (%s, %s, %s, %s, %s, 'extraction_failed', 1, %s, """
        + _SOURCE_URLS_SQL
        + """)
        ON CONFLICT (url) DO NOTHING
        RETURNING id
        """,
        (
            source_id,
            run_id,
            link,
            title if isinstance(title, str) else None,
            Jsonb(raw),
            failure.reason,
            *_source_urls_params(link, source_id),
        ),
    ).fetchone()
    return row is not None
