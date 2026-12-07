r"""Experiment, steps 2 and 3 together: from the LinkedIn alerts to each job's own page.

Reads the newest emails of the `Job Alerts` folder (read-only, messages stay unread), lists each
job once, then searches for its employer's page (search A of `search_alerts.py`). For each job it
prints one line, then one line per search result with the list page (`careers_url`) that result
points to. The search service only receives the title, company and city. No page is fetched and
no LinkedIn link is opened. Raw emails are never saved. With `--extra-rows`, jobs from a CSV
(such as `arbeitnow_rows.csv`) are mixed in one by one with the alerts' jobs (`--extra-limit`).

Needs three variables in the environment (Docker passes them in from `.env`; nothing here opens
that file or prints them): EMAIL, APP_SPECIFIC_PASSWORD and LANGSEARCH_API_KEY. The image needs a
rebuild (`--build`) when src/ changed:
    docker compose run --build --rm --no-deps -v "$PWD/experiments:/app/experiments" worker \\
        /app/.venv/bin/python experiments/alerts_to_pages.py \\
        --extra-rows experiments/arbeitnow_rows.csv
"""

import argparse
import logging
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import chain, zip_longest
from pathlib import Path

import httpx
from check_mailbox import EMAIL_VARIABLE, PASSWORD_VARIABLE, MailboxError, settings_from_environment
from read_alerts import DEFAULT_LIMIT, collect, read_messages, write_rows
from search_alerts import (
    AlertRow,
    payload_a,
    read_rows,
    result_records,
    run_search,
    write_results,
)

from job_scout.apply_link.links import careers_url_from
from job_scout.apply_link.search import KEY_VARIABLE, Outcome
from job_scout.http import HttpError
from job_scout.sources.linkedin import AlertJob

logger = logging.getLogger("alerts_to_pages")

SEARCH_LABEL = "A: boards left out"


@dataclass
class SearchRun:
    """What searching a list of jobs produced."""

    records: list[list[str]] = field(default_factory=list)
    verdicts: Counter[str] = field(default_factory=Counter)
    tokens: int = 0
    limit_reached: bool = False


def search_jobs(
    client: httpx.Client,
    api_key: str,
    jobs: list[AlertJob],
    on_result: Callable[[int, AlertJob, Outcome], None],
) -> SearchRun:
    """Search for each job, one at a time, and stop at the first 429 (a limit was reached).

    A failed search for one job is logged and skipped; the others still run.
    """
    run = SearchRun()
    for number, job in enumerate(jobs, 1):
        row = AlertRow(job.linkedin_job_id, job.title, job.company, job.city)
        try:
            outcome = run_search(client, api_key, row, payload_a(row))
        except HttpError as error:
            if error.status == 429:
                logger.error("Limit reached (429), stopping. %s", error.reason)
                run.limit_reached = True
                break
            logger.warning("Search for job %s failed: %s", job.linkedin_job_id, error.reason)
            continue
        run.tokens += outcome.tokens
        run.verdicts[outcome.verdict] += 1
        run.records += result_records(row, SEARCH_LABEL, outcome)
        on_result(number, job, outcome)
    return run


def mix(first: list[AlertJob], second: list[AlertJob]) -> list[AlertJob]:
    """Alternate the jobs of two lists, so a run cut short still has some of each."""
    pairs = zip_longest(first, second)
    return [job for job in chain.from_iterable(pairs) if job is not None]


def format_hits(outcome: Outcome) -> list[str]:
    """One line per search result: tag, title match, the link, and the list page it points to.

    The result `judge` picked is marked with `*`. Shown so we can decide how to choose.
    """
    return [
        f"      {'*' if hit.url == outcome.url else ' '} {rank} {tag:5} "
        f"{'title' if matched else '-    '} {hit.url}  ->  {careers_url_from(hit.url) or '-'}"
        for rank, (hit, tag, matched) in enumerate(outcome.marked, 1)
    ]


def _read_extra(path: Path | None) -> list[AlertRow]:
    """The extra rows, or none when no file was given."""
    return read_rows(path) if path is not None else []


def main() -> int:
    """Read the alerts, search for every job and write the results. Returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--rows-out", type=Path, default=Path("experiments/out/linkedin_rows.csv"))
    parser.add_argument("--out", type=Path, default=Path("experiments/out/linkedin_results.csv"))
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="newest emails to read")
    parser.add_argument(
        "--extra-rows", type=Path, help="CSV of more jobs (the columns of arbeitnow_rows.csv)"
    )
    parser.add_argument("--extra-limit", type=int, default=30, help="how many extra jobs to use")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if args.extra_rows is not None and not args.extra_rows.is_file():
        logger.error("No such file: %s", args.extra_rows)
        return 2
    settings, api_key = settings_from_environment(), os.environ.get(KEY_VARIABLE)
    if settings is None or not api_key:
        logger.error(
            "Need %s, %s and %s in the environment", EMAIL_VARIABLE, PASSWORD_VARIABLE, KEY_VARIABLE
        )
        return 2
    try:
        messages = read_messages(settings, args.limit)
    except MailboxError as error:
        logger.error("%s", error)
        return 1

    alerts = collect(messages)
    write_rows(args.rows_out, alerts.jobs)
    extra = [AlertJob(**vars(row)) for row in _read_extra(args.extra_rows)[: args.extra_limit]]
    jobs = mix(alerts.jobs, extra)
    extra_ids = {job.linkedin_job_id for job in extra}
    print(f'Read {alerts.emails} emails from "{settings.folder}", {alerts.emails_with_jobs} with')
    print(
        f"jobs: {len(alerts.jobs)} different jobs from LinkedIn (LI) and {len(extra)} extra (AN)."
    )
    print("Searching for each one's own page:\n")

    def show(number: int, job: AlertJob, outcome: Outcome) -> None:
        source = "AN" if job.linkedin_job_id in extra_ids else "LI"
        print(
            f"[{number}/{len(jobs)}] {source} {outcome.verdict:12} {job.company[:28]:28}", end=" "
        )
        print(f"| {job.title[:40]:40} | {outcome.url}")
        print("\n".join(format_hits(outcome)))

    with httpx.Client() as client:
        run = search_jobs(client, api_key, jobs, show)

    write_results(args.out, run.records)
    print("\nHow the best result of each search was judged:")
    for verdict, count in sorted(run.verdicts.items()):
        print(f"  {verdict:12} {count}")
    print(f"\nTokens used: {run.tokens}. Jobs in {args.rows_out}, every result in {args.out}.")
    return 1 if run.limit_reached else 0


if __name__ == "__main__":
    raise SystemExit(main())
