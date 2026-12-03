"""Pipeline step 3: mark a job that is already known under the same company as a duplicate.

The ideal is one row per job, reached by saving the company's own page as the job's `url`.
This step is the fallback for postings that could not be traced to that page. It only
compares jobs of the same company, and goes from cheap to expensive:

1. the same location (a missing one never contradicts), then
2. the same description hash, an exact copy, or
3. a near copy: text similarity (`pg_trgm`) above a minimum, the same title and posted
   close in time.

Anything left undecided stays an original. A later step may ask an LLM about those.
A duplicate keeps its row and points to the original through `duplicate_of`; nothing is
deleted. The original is the job of that company that was deduped first, so the order in
which jobs are processed decides it, not their ids.
"""

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

logger = logging.getLogger(__name__)

# Starting values, to tune with real data (see docs/on_going.md).
SIMILARITY_MINIMUM = 0.8
TIME_WINDOW = timedelta(days=14)

_NOT_WORD = re.compile(r"[\W_]+")
# "(m/f/d)", "[w/m/x]": gender tags and the like, not part of the job's name.
_BRACKETED = re.compile(r"\([^)]*\)|\[[^\]]*\]")


@dataclass(frozen=True)
class JobFacts:
    """What the ladder compares between two jobs of the same company.

    Attributes:
        description_hash: See `description_hash`.
        title: The job title, if there is one.
        location: The location as the source wrote it, if there is one.
        seen_at: When it was posted, or when we found it if the source gives no date.
    """

    description_hash: str
    title: str | None
    location: str | None
    seen_at: datetime


@dataclass(frozen=True)
class Candidate:
    """An original of the same company that a new job may duplicate."""

    job_id: int
    facts: JobFacts
    similarity: float


def _words(text: str) -> str:
    """Lowercase text with punctuation and spacing reduced to single spaces."""
    return _NOT_WORD.sub(" ", text.lower()).strip()


def description_hash(description: str) -> str:
    """Return a fingerprint of a description that ignores case, punctuation and spacing.

    Two boards that publish the same text with different punctuation or line breaks give
    the same hash.
    """
    return hashlib.sha256(_words(description).encode()).hexdigest()


def same_location(first: str | None, second: str | None) -> bool:
    """Whether two locations can be the same place. A missing location never contradicts.

    "Berlin" and "Berlin, Germany" are the same place: one starts with the other, word for
    word. "York" and "New York" are not.
    """
    a, b = _words(first or ""), _words(second or "")
    if not a or not b:
        return True
    return f"{a} ".startswith(f"{b} ") or f"{b} ".startswith(f"{a} ")


def same_title(first: str | None, second: str | None) -> bool:
    """Whether two titles are the same once case, punctuation and "(m/f/d)" tags are ignored.

    Strict on purpose: "Senior Python Developer" and "Python Developer" are different jobs.
    """
    if not first or not second:
        return False
    a, b = _words(_BRACKETED.sub(" ", first)), _words(_BRACKETED.sub(" ", second))
    return bool(a) and a == b


def is_duplicate(new: JobFacts, other: Candidate) -> bool:
    """Run the ladder for a new job against one original of the same company."""
    if not same_location(new.location, other.facts.location):
        return False
    if new.description_hash == other.facts.description_hash:
        return True
    return (
        other.similarity >= SIMILARITY_MINIMUM
        and same_title(new.title, other.facts.title)
        and abs(new.seen_at - other.facts.seen_at) <= TIME_WINDOW
    )


def find_original(new: JobFacts, candidates: list[Candidate]) -> int | None:
    """Return the id of the original that the new job duplicates, if any.

    When several match, the most similar text wins, then the lowest id, so the answer
    does not depend on the order of the list.
    """
    matches = [candidate for candidate in candidates if is_duplicate(new, candidate)]
    if not matches:
        return None
    return min(matches, key=lambda candidate: (-candidate.similarity, candidate.job_id)).job_id


def dedupe_job(conn: psycopg.Connection, job_id: int) -> int | None:
    """Store the job's hash and point it to the original it duplicates, if any.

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
        """
        SELECT company_id, description, title, location, coalesce(posted_at, fetched_at)
        FROM jobs WHERE id = %s
        """,
        (job_id,),
    ).fetchone()
    if row is None or row[0] is None or row[1] is None:
        raise ValueError(f"Job {job_id} has no company or description to dedupe")
    company_id, description, title, location, seen_at = row
    new = JobFacts(description_hash(description), title, location, seen_at)

    # One company is deduped by one worker at a time. Without this, two copies of the same
    # posting handled at once would not see each other and would both become originals.
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"dedupe-company-{company_id}",)
    )

    # Only originals that were deduped already (they have a hash) can be duplicated. A
    # company has few open jobs, so comparing with all of them is cheap.
    candidates = [
        Candidate(found[0], JobFacts(found[4], found[1], found[2], found[3]), float(found[5]))
        for found in conn.execute(
            """
            SELECT o.id, o.title, o.location, coalesce(o.posted_at, o.fetched_at),
                   o.description_hash, similarity(o.description, %s)
            FROM jobs o
            WHERE o.company_id = %s AND o.id <> %s
              AND o.duplicate_of IS NULL AND o.description_hash IS NOT NULL
            """,
            (description, company_id, job_id),
        )
    ]
    original = find_original(new, candidates)

    # Running this again for the same job gives the same answer, so a second worker that
    # picked the same job does no harm.
    updated = conn.execute(
        "UPDATE jobs SET description_hash = %s, duplicate_of = %s WHERE id = %s RETURNING id",
        (new.description_hash, original, job_id),
    ).fetchone()
    if updated is None:
        raise ValueError(f"Job {job_id} was deleted while it was being deduped")
    return original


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
