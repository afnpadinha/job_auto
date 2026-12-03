"""Pipeline step 1 for Arbeitnow: fetch one page, keep English postings, save them, log the run.

The run is claimed and committed first, so other workers see that the source is being
fetched (see `start_run`). The postings and the run's counts are then saved in a single
transaction, so the counts always match what was saved. A failed run is still closed and
committed, with the reason, so its log row is never lost.
"""

import logging
from dataclasses import dataclass

import httpx
import psycopg

from job_scout.pipeline.language import keep_english
from job_scout.pipeline.save import save_failure, save_posting
from job_scout.pipeline.trigger import finish_run, lock_open_run, start_run
from job_scout.sources.arbeitnow import fetch_page, parse_arbeitnow
from job_scout.sources.errors import FetchError, RunErrorType

logger = logging.getLogger(__name__)

# The reason is stored in source_runs.error; keep an odd, very long message from filling it.
MAX_ERROR_LENGTH = 500


@dataclass(frozen=True)
class FetchOutcome:
    """What one fetch of a source did. The same numbers are stored in `source_runs`.

    Attributes:
        run_id: The `source_runs` row of this fetch.
        found: Postings the source returned, including the dropped non-English ones.
        new: Postings saved as new jobs.
        failed: Postings that could not be read or stored.
        dropped: Postings dropped because they are not in English. Not stored anywhere.
        error: Why the whole fetch failed, if it did.
    """

    run_id: int
    found: int = 0
    new: int = 0
    failed: int = 0
    dropped: int = 0
    error: FetchError | None = None


def fetch_arbeitnow(
    conn: psycopg.Connection, client: httpx.Client, source_id: int, base_url: str
) -> FetchOutcome | None:
    """Fetch the newest Arbeitnow page and save its English postings.

    Commits by itself: once to claim the source and once when the run is closed.

    Args:
        conn: A connection of this worker. Do not share it with another thread.
        client: The HTTP client to use. Tests pass one with a fake transport.
        source_id: The id of the `arbeitnow` row in `sources`.
        base_url: The API address of that row, so editing it in sources.yaml changes where
            the fetch goes.

    Returns:
        What the fetch did, or None if the source is already being fetched by another
        worker, in which case nothing was done.

    Raises:
        Exception: Anything unexpected (a bug, a database problem) is re-raised after the
            run has been closed with the reason and the type `other`.
    """
    run_id = start_run(conn, source_id)
    conn.commit()  # make the claim visible to other workers before the slow part starts
    if run_id is None:
        return None
    try:
        return _fetch_and_save(conn, client, source_id, run_id, base_url)
    except FetchError as error:
        _close_failed(conn, run_id, error.reason, error.error_type)
        return FetchOutcome(run_id=run_id, error=error)
    except Exception as error:
        _close_failed(conn, run_id, f"{type(error).__name__}: {error}", "other")
        raise


def _fetch_and_save(
    conn: psycopg.Connection, client: httpx.Client, source_id: int, run_id: int, base_url: str
) -> FetchOutcome:
    """Fetch, parse and filter a page, then save it and close the run in one transaction."""
    parsed = parse_arbeitnow(fetch_page(client, base_url))
    english, dropped = keep_english(parsed.postings)
    found = len(parsed.postings) + len(parsed.failures)
    new = 0
    failed = len(parsed.failures)

    with conn.transaction():
        # Locked until this transaction ends, so the abandon sweep cannot close the run while
        # we save. If it already did, our page is late: save nothing and leave its record.
        if not lock_open_run(conn, run_id):
            raise FetchError(
                "other", "the run was closed as abandoned before its postings were saved"
            )
        # Each posting gets its own savepoint: a value the database cannot store (such as
        # a NUL character) loses that posting only, not the whole page. Other database
        # errors are bugs and are not caught here.
        for posting in english:
            try:
                with conn.transaction():
                    if save_posting(conn, posting, source_id, run_id):
                        new += 1
            except psycopg.DataError as error:
                failed += 1
                logger.warning("Could not store posting %s: %s", posting.url, error)
        for failure in parsed.failures:
            try:
                with conn.transaction():
                    save_failure(conn, failure, source_id, run_id)
            except psycopg.DataError as error:
                logger.warning("Could not store unreadable posting: %s", error)
        finish_run(conn, run_id, found=found, new=new, failed=failed)

    return FetchOutcome(run_id=run_id, found=found, new=new, failed=failed, dropped=len(dropped))


def _close_failed(
    conn: psycopg.Connection, run_id: int, reason: str, error_type: RunErrorType
) -> None:
    """Close the run as failed and commit, after dropping anything half saved."""
    conn.rollback()
    if not finish_run(conn, run_id, error=reason[:MAX_ERROR_LENGTH], error_type=error_type):
        logger.warning("Run %s was already closed, keeping its record (%s)", run_id, reason)
    conn.commit()
