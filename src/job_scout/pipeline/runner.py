"""Run the worker for ever: sync sources.yaml, run one cycle, wait, repeat.

The file is read at the start of every cycle, so an edit takes effect on the next one and
nothing has to be restarted. Nothing here may crash the loop: a broken file or a failed
cycle is logged, and the next cycle tries again.
"""

import logging
import signal
from collections.abc import Mapping
from pathlib import Path
from threading import Event
from types import FrameType

import httpx

from job_scout.db.connection import connect
from job_scout.pipeline.worker import FETCHERS, CycleReport, Fetcher, run_cycle
from job_scout.sources.sync import load_sources, sync_sources

logger = logging.getLogger(__name__)

# Waited after each cycle. A run left open for 12 minutes counts as abandoned (see
# `MAX_RUN_AGE`), which only works if cycles come at least that often.
CYCLE_EVERY_SECONDS = 15 * 60


def sync_sources_file(database_url: str, path: Path) -> bool:
    """Make the `sources` table match the sources.yaml at `path`.

    A missing, unreadable, badly encoded or invalid file, or a database error, is logged and
    the worker carries on with the sources already in the database, so a problem with the
    file never stops the fetching. This function never raises.

    Returns:
        True if the table was synced, False if the file could not be used.
    """
    try:
        entries = load_sources(path)
        with connect(database_url) as conn:  # commits when the block ends well
            sync_sources(conn, entries)
    except Exception:  # a config problem must never end the loop, whatever it turns out to be
        logger.exception("Could not sync %s, carrying on with the sources already known", path)
        return False
    return True


def run_once(
    database_url: str,
    client: httpx.Client,
    sources_file: Path,
    fetchers: Mapping[str, Fetcher] | None = None,
) -> CycleReport | None:
    """Sync the sources file, then run one cycle.

    Returns:
        The cycle's report, or None if the cycle itself crashed (for example the database
        is down). The crash is logged and the caller carries on.
    """
    sync_sources_file(database_url, sources_file)
    try:
        return run_cycle(database_url, client, FETCHERS if fetchers is None else fetchers)
    except Exception:  # the last line of defence of a loop that must not die
        logger.exception("The worker cycle crashed, trying again next time")
        return None


def run_forever(
    database_url: str,
    client: httpx.Client,
    sources_file: Path,
    stop: Event,
    *,
    every_seconds: float = CYCLE_EVERY_SECONDS,
    fetchers: Mapping[str, Fetcher] | None = None,
) -> None:
    """Run cycles until `stop` is set.

    The wait between cycles ends the moment `stop` is set, and a cycle that is running is
    allowed to finish first, so no run is left open.

    Args:
        database_url: Where to connect.
        client: The HTTP client shared by all fetches.
        sources_file: The sources.yaml to sync at the start of every cycle.
        stop: Set it (from a signal handler or another thread) to end the loop.
        every_seconds: The wait after each cycle.
        fetchers: The fetch step of each source, by name. Tests pass fakes.
    """
    while not stop.is_set():
        run_once(database_url, client, sources_file, fetchers)
        stop.wait(every_seconds)
    logger.info("Stopped")


def stop_on_signals(stop: Event) -> None:
    """Set `stop` on SIGTERM (what `docker stop` sends) and SIGINT (Ctrl+C in a terminal).

    Must be called from the main thread.
    """

    def handler(signum: int, frame: FrameType | None) -> None:
        logger.info("Received %s, stopping after the current cycle", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)
