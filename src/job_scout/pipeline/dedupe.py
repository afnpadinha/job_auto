"""Pipeline step 3: mark a job that is already known under the same company as a duplicate.

A duplicate keeps its row and points to the original through `duplicate_of`; nothing is
deleted. The original is the job of that company that was deduped first, so the order in
which jobs are processed decides it, not their ids.
"""

import hashlib
import logging
import re

import psycopg

logger = logging.getLogger(__name__)

_NOT_WORD = re.compile(r"[\W_]+")


def description_hash(description: str) -> str:
    """Return a fingerprint of a description that ignores case, punctuation and spacing.

    Two boards that publish the same text with different punctuation or line breaks give
    the same hash.
    """
    cleaned = _NOT_WORD.sub(" ", description.lower()).strip()
    return hashlib.sha256(cleaned.encode()).hexdigest()


def dedupe_job(conn: psycopg.Connection, job_id: int) -> int | None:
    """Store the job's hash and point it to the original if its company already has the text.

    Does not commit: the lock below is held until the caller commits or rolls back. Safe to
    call twice for the same job and from several workers at once.

    Args:
        conn: A connection of this worker.
        job_id: A job that has a company and a description.

    Returns:
        The id of the original this job duplicates, or None if it is an original.

    Raises:
        ValueError: If the job does not exist or has no company or description.
    """
    row = conn.execute(
        "SELECT company_id, description FROM jobs WHERE id = %s", (job_id,)
    ).fetchone()
    if row is None or row[0] is None or row[1] is None:
        raise ValueError(f"Job {job_id} has no company or description to dedupe")
    company_id, description = row

    # One company is deduped by one worker at a time. Without this, two copies of the same
    # posting handled at once would not see each other and would both become originals.
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"dedupe-company-{company_id}",)
    )

    # Running this again for the same job gives the same answer, so a second worker that
    # picked the same job does no harm.
    hash_ = description_hash(description)
    updated = conn.execute(
        """
        UPDATE jobs
           SET description_hash = %s,
               duplicate_of = (SELECT o.id FROM jobs o
                                WHERE o.company_id = jobs.company_id
                                  AND o.id <> jobs.id
                                  AND o.description_hash = %s
                                  AND o.duplicate_of IS NULL
                                LIMIT 1)
         WHERE id = %s
        RETURNING duplicate_of
        """,
        (hash_, hash_, job_id),
    ).fetchone()
    if updated is None:
        raise ValueError(f"Job {job_id} was deleted while it was being deduped")
    return updated[0]


def dedupe_new_jobs(conn: psycopg.Connection) -> int:
    """Dedupe every job that has not been deduped yet, committing after each one.

    Committing per job keeps each company lock short, so other workers are not held up.
    Jobs without a company or a description (extraction failures) are left alone.

    Returns:
        How many jobs were found to be duplicates.
    """
    job_ids = [
        found[0]
        for found in conn.execute(
            """
            SELECT id FROM jobs
            WHERE status = 'new' AND description_hash IS NULL
              AND company_id IS NOT NULL AND description IS NOT NULL
            ORDER BY id
            """
        )
    ]
    conn.commit()  # end the read transaction, so the first job's lock starts clean
    duplicates = 0
    for job_id in job_ids:
        if dedupe_job(conn, job_id) is not None:
            duplicates += 1
        conn.commit()
    logger.info("Deduped %d new job(s), %d duplicate(s)", len(job_ids), duplicates)
    return duplicates
