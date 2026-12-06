"""Save parsed postings, and the ones that could not be parsed, into the database.

Duplicates are stopped by the database, not by a separate check, so two workers can never
both insert the same row: a company name is unique, a job link is unique, and so is the same
text at the same company and place (see `jobs_same_text_uq`). A posting that turns out to be a
job we already have creates no row: it is attached to that job, through its fetch and its
listing. None of these functions commit. The caller owns the transaction.

Every posting is staged: its raw payload goes into `job_fetches` (one row per link, so
seeing a posting again updates its row), and a posting that became a job is listed on its
source in `job_listings`. A posting that could not be read is only staged, as `failed`: it
has no job. All of it is written in the caller's transaction.
"""

from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from job_scout.pipeline.dedupe import description_hash
from job_scout.sources.links import clean_link
from job_scout.sources.models import JobPosting, ParseFailure


def _existing_job_id(
    conn: psycopg.Connection,
    company_id: int,
    url: str | None,
    text_hash: str,
    location: str | None,
) -> int:
    """Return the id of the job a posting turned out to be, once the database refused it.

    The link decides first. Otherwise it is the job with the same text, company and place,
    the same rule as the unique index `jobs_same_text_uq`.
    """
    row = None
    if url is not None:
        row = conn.execute("SELECT id FROM jobs WHERE apply_url = %s", (url,)).fetchone()
    if row is None:
        row = conn.execute(
            """
            SELECT id FROM jobs
            WHERE company_id = %s AND description_hash = %s
              AND lower(btrim(coalesce(location, ''))) = lower(btrim(coalesce(%s::text, '')))
            """,
            (company_id, text_hash, location),
        ).fetchone()
    # The insert only does nothing when one of the unique rules matched an existing job.
    assert row is not None
    return row[0]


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


def _link_of(raw: Any) -> str | None:
    """Return the posting's link from its raw payload, or None if it has no usable one."""
    url = raw.get("url") if isinstance(raw, dict) else None
    return clean_link(url) if isinstance(url, str) else None


def _stage_failure(conn: psycopg.Connection, failure: ParseFailure, run_id: int) -> None:
    """Record that this posting was fetched but could not be read.

    Each failed read of the same link counts as one more attempt. A posting that was already
    read is never marked as failed again. No job is linked: an unreadable posting has none.
    """
    url = _link_of(failure.raw)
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
    """Save a posting as a new job, unless it is a job we already have.

    It is a job we already have when its link is known, or when a job of the same company has
    the same text at the same place. Then no row is added: the posting is attached to that
    job, so a second board's copy of a job is one job with two listings. An existing job is
    never touched. A link that failed to read earlier has no job, so when it reads well it
    simply becomes a new one, and its `job_fetches` row turns from `failed` to `done`. The
    database picks the winner when two workers save the same job at once.

    Returns:
        True if a new job was saved, False if it was a job we already have. Either way the
        posting is staged in `job_fetches` and listed in `job_listings`.
    """
    company_id = find_or_create_company(conn, posting.company_name)
    text_hash = description_hash(posting.description)
    row = conn.execute(
        """
        INSERT INTO jobs (company_id, apply_url, title, location, work_mode,
                          employment_type, description, description_hash, posted_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT DO NOTHING
        RETURNING id
        """,
        (
            company_id,
            posting.url,
            posting.title,
            posting.location,
            posting.work_mode,
            posting.employment_type,
            posting.description,
            text_hash,
            posting.posted_at,
        ),
    ).fetchone()
    if row is not None:
        job_id = row[0]
    else:
        job_id = _existing_job_id(conn, company_id, posting.url, text_hash, posting.location)
    _stage_posting(conn, posting, job_id, source_id, run_id)
    return row is not None


def save_failure(conn: psycopg.Connection, failure: ParseFailure, run_id: int) -> None:
    """Record a posting that could not be read, as a `failed` row in `job_fetches`.

    The original data is kept in `raw` and the reason in `last_error`, so it can be retried.
    No job is created. Each time the same link fails again it counts one more attempt, and a
    posting that was already read is left as it is.
    """
    _stage_failure(conn, failure, run_id)
