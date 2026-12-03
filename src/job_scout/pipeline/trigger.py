"""Pipeline step 0: find the sources that are due and log each run in `source_runs`.

None of these functions commit. The caller owns the transaction.
"""

from dataclasses import dataclass
from datetime import timedelta

import psycopg
from psycopg.rows import class_row

from job_scout.sources.errors import RunErrorType

# A fetch has a 20 second timeout per request, so a run still open after 12 minutes means the
# worker crashed. It stays under the 15 minute worker cycle, so a crashed source is freed by
# the next cycle. Closing a run that is still alive would let a second worker fetch the same
# source, so do not go much lower.
MAX_RUN_AGE = timedelta(minutes=12)


@dataclass(frozen=True)
class DueSource:
    """A source that is due to be fetched."""

    source_id: int
    name: str
    method: str


def due_sources(conn: psycopg.Connection) -> list[DueSource]:
    """Return the sources that are due, those never fetched first, then the longest waiting."""
    with conn.cursor(row_factory=class_row(DueSource)) as cur:
        cur.execute(
            """
            SELECT source_id, name, method
            FROM source_health
            WHERE is_due
            ORDER BY last_run_at NULLS FIRST, source_id
            """
        )
        return cur.fetchall()


def start_run(conn: psycopg.Connection, source_id: int) -> int | None:
    """Claim a source by opening a run for it, unless it is already being fetched.

    The open run row is the lock: the database allows only one unfinished run per
    source, so of two workers calling this at once, exactly one gets a run.
    Commit right after, so other workers can see the claim. A worker that calls this
    while another's claim is still uncommitted waits until that one commits or rolls back.

    Returns:
        The id of the new `source_runs` row, or None if the source already has an
        unfinished run, in which case the caller must skip it.
    """
    row = conn.execute(
        """
        INSERT INTO source_runs (source_id) VALUES (%s)
        ON CONFLICT (source_id) WHERE finished_at IS NULL DO NOTHING
        RETURNING id
        """,
        (source_id,),
    ).fetchone()
    return None if row is None else row[0]


def close_abandoned_runs(conn: psycopg.Connection, max_age: timedelta = MAX_RUN_AGE) -> int:
    """Close runs that were left open by a crash, so their source can be fetched again.

    The open run row blocks its source (see `start_run`), so a worker that dies mid-run
    would block that source forever. Call this before picking due sources. A closed run
    counts as a failure in `source_health`.

    Args:
        conn: An open connection.
        max_age: How long a run may stay open before it counts as abandoned.

    Returns:
        How many runs were closed.
    """
    minutes = int(max_age.total_seconds() // 60)
    cur = conn.execute(
        """
        UPDATE source_runs
           SET finished_at = now(), error = %s, error_type = 'other'
         WHERE finished_at IS NULL AND started_at < now() - %s
        """,
        (f"abandoned: run was still open after {minutes} minutes", max_age),
    )
    return cur.rowcount


def finish_run(
    conn: psycopg.Connection,
    run_id: int,
    *,
    found: int = 0,
    new: int = 0,
    failed: int = 0,
    error: str | None = None,
    error_type: RunErrorType | None = None,
) -> None:
    """Close a run with its counts. A run with an `error` counts as failed.

    Args:
        conn: An open connection.
        run_id: The id returned by `start_run`.
        found: Postings the source returned.
        new: Postings not seen before.
        failed: Postings that could not be read.
        error: The readable reason the whole run failed, if it did.
        error_type: The category of that failure. Must be given together with `error`.

    Raises:
        ValueError: If there is no run with this id.
        psycopg.errors.CheckViolation: If only one of `error` and `error_type` is given.
    """
    cur = conn.execute(
        """
        UPDATE source_runs
           SET finished_at = now(), found = %s, new = %s, failed = %s,
               error = %s, error_type = %s
         WHERE id = %s
        """,
        (found, new, failed, error, error_type, run_id),
    )
    if cur.rowcount == 0:
        raise ValueError(f"No source run with id {run_id}")
