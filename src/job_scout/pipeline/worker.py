"""Pipeline step 0, the worker: one cycle fetches every source that is due.

A cycle first frees sources blocked by a crashed run, then fetches the due sources side by
side, each in its own thread with its own database connection. A source that fails does not
stop the others: its error is logged, kept in the report and (by the fetch step) in its run.
Duplicates are stopped as each job is saved, so there is no separate dedupe step.
"""

import logging
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx
import psycopg

from job_scout.db.connection import connect
from job_scout.pipeline.fetch import FetchOutcome, fetch_arbeitnow
from job_scout.pipeline.trigger import DueSource, close_abandoned_runs, due_sources

logger = logging.getLogger(__name__)

# A fetch step gets its own connection, a shared HTTP client, the source id and the source's
# `base_url` (so the address comes from sources.yaml, not from the code).
Fetcher = Callable[[psycopg.Connection, httpx.Client, int, str], FetchOutcome | None]

# One entry per parser, keyed by `sources.name`. A due source without an entry is skipped.
FETCHERS: dict[str, Fetcher] = {"arbeitnow": fetch_arbeitnow}

# The `sources.method` each parser speaks. A source whose row says something else (someone
# edited sources.yaml) is skipped with a warning, instead of quietly running a parser that no
# longer matches. Keep it in step with FETCHERS: a test checks they list the same names.
METHODS: dict[str, str] = {"arbeitnow": "api"}

# Few, because every source is a different website and the work is mostly waiting for them.
MAX_WORKERS = 4


@dataclass(frozen=True)
class SourceResult:
    """What happened to one source in a cycle.

    Attributes:
        name: The source name.
        outcome: What the fetch did, or None if another worker already had the source.
        error: The exception that stopped the fetch, if one did.
    """

    name: str
    outcome: FetchOutcome | None = None
    error: Exception | None = None


@dataclass(frozen=True)
class CycleReport:
    """What one cycle did.

    Attributes:
        abandoned: Runs closed because a crashed worker left them open.
        results: One entry per source that was fetched or attempted.
        skipped: Names of due sources that have no parser yet.
    """

    abandoned: int
    results: list[SourceResult]
    skipped: list[str]


def run_cycle(
    database_url: str,
    client: httpx.Client,
    fetchers: Mapping[str, Fetcher] = FETCHERS,
    max_workers: int = MAX_WORKERS,
    methods: Mapping[str, str] = METHODS,
) -> CycleReport:
    """Fetch every source that is due, a few at a time.

    Args:
        database_url: Where to connect. Each thread opens its own connection from it.
        client: The HTTP client shared by all fetches (httpx clients are thread safe).
        fetchers: The fetch step of each source, by source name.
        max_workers: The most sources fetched at the same time.
        methods: The `sources.method` each parser speaks, by source name. A parser with no
            entry is not checked (tests use that for their fakes).

    Returns:
        The report of the cycle. A source that raised is in `results` with its `error`.
    """
    with connect(database_url) as conn:
        abandoned = close_abandoned_runs(conn)
        due = due_sources(conn)
    if abandoned:
        logger.warning("Closed %d abandoned run(s)", abandoned)

    skipped: list[str] = []
    to_fetch: list[DueSource] = []
    for source in due:
        if source.name not in fetchers:
            logger.warning("Source %s is due but has no parser, skipping it", source.name)
            skipped.append(source.name)
        elif methods.get(source.name, source.method) != source.method:
            logger.warning(
                "Source %s is configured as method %s but its parser speaks %s, skipping it",
                source.name,
                source.method,
                methods[source.name],
            )
            skipped.append(source.name)
        else:
            to_fetch.append(source)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [
            pool.submit(_fetch_source, database_url, client, source, fetchers[source.name])
            for source in to_fetch
        ]
        results = [future.result() for future in futures]
    return CycleReport(abandoned=abandoned, results=results, skipped=skipped)


def _fetch_source(
    database_url: str, client: httpx.Client, source: DueSource, fetcher: Fetcher
) -> SourceResult:
    """Fetch one source on its own connection. Never raises, so one source cannot stop others."""
    try:
        with connect(database_url) as conn:
            return SourceResult(
                source.name, outcome=fetcher(conn, client, source.source_id, source.base_url)
            )
    except Exception as error:  # returned in the result and logged, so it is not swallowed
        logger.exception("Fetching source %s failed", source.name)
        return SourceResult(source.name, error=error)
