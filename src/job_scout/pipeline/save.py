"""Save parsed postings, and the ones that could not be parsed, into the database.

Duplicates are stopped by the database (unique company name, unique job URL), not by
a separate check, so two workers can never both insert the same row. None of these
functions commit. The caller owns the transaction.

Every posting is also staged: its raw payload goes into `job_fetches` (one row per link, so
seeing a posting again updates its row), and a posting that became a job is listed on its
source in `job_listings`. Both are written in the caller's transaction, next to the job.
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


def _job_id_for_url(conn: psycopg.Connection, url: str) -> int | None:
    """Return the id of the job saved under this URL, or None if there is none."""
    row = conn.execute("SELECT id FROM jobs WHERE url = %s", (url,)).fetchone()
    return None if row is None else row[0]


def _stage_posting(
    conn: psycopg.Connection, posting: JobPosting, job_id: int, source_id: int, run_id: int
) -> None:
    """Record that this posting was fetched and read, and where its job is listed.

    A second sight of the same link updates its row instead of adding one, and keeps the failed
    attempts counted so far. Postings without a link cannot be matched, so each one adds a row
    until the 30 day cleanup removes it.
    """
    conn.execute(
        """
        INSERT INTO job_fetches (source_run_id, job_id, url, raw, extraction_status)
        VALUES (%s, %s, %s, %s, 'done')
        ON CONFLICT (url) DO UPDATE
           SET source_run_id = EXCLUDED.source_run_id, job_id = EXCLUDED.job_id,
               raw = EXCLUDED.raw, fetched_at = now(),
               extraction_status = 'done', last_error = NULL
        """,
        (run_id, job_id, posting.url, Jsonb(posting.raw)),
    )
    if posting.url is None:
        return
    # GREATEST: now() is the start of this transaction. A slower worker can reach a listing that
    # another worker created after that moment, and last_seen must never go before first_seen.
    conn.execute(
        """
        INSERT INTO job_listings (source_id, job_id, listing_url)
        VALUES (%s, %s, %s)
        ON CONFLICT (source_id, listing_url) DO UPDATE
           SET last_seen = GREATEST(job_listings.last_seen, now())
        """,
        (source_id, job_id, posting.url),
    )


def _stage_failure(
    conn: psycopg.Connection, failure: ParseFailure, url: str | None, run_id: int
) -> None:
    """Record that this posting was fetched but could not be read.

    Each failed read of the same link counts as one more attempt. A posting that was already
    read is never marked as failed again. No job is linked: an unreadable posting has none.
    """
    conn.execute(
        """
        INSERT INTO job_fetches (source_run_id, url, raw, extraction_status,
                                 extraction_attempts, last_error)
        VALUES (%s, %s, %s, 'failed', 1, %s)
        ON CONFLICT (url) DO UPDATE
           SET source_run_id = EXCLUDED.source_run_id, raw = EXCLUDED.raw, fetched_at = now(),
               extraction_status = 'failed', last_error = EXCLUDED.last_error,
               extraction_attempts = job_fetches.extraction_attempts + 1
         WHERE job_fetches.extraction_status <> 'done'
        """,
        (run_id, url, Jsonb(failure.raw), failure.reason),
    )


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
        known. Either way the posting is staged in `job_fetches` and listed in `job_listings`.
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
    if row is not None:
        job_id = row[0]
    else:
        # The URL is already saved (a posting without a URL always inserts), so the job exists.
        assert posting.url is not None
        found = _job_id_for_url(conn, posting.url)
        assert found is not None
        job_id = found
    _stage_posting(conn, posting, job_id, source_id, run_id)
    return row is not None


def save_failure(
    conn: psycopg.Connection, failure: ParseFailure, source_id: int, run_id: int
) -> bool:
    """Save a posting that could not be read, marked `extraction_failed` with its reason.

    The original data is kept in `raw`, so it can be retried later. It is also staged in
    `job_fetches` as `failed`, one more attempt each time the same link fails again.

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
    _stage_failure(conn, failure, link, run_id)
    return row is not None
