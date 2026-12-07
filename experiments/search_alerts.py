"""Experiment: can a web search find the employer's own posting for each LinkedIn alert row?

For every row of a CSV (`alert_rows.csv` by default) it runs LangSearch searches, one at a time:
  A. title + company + city, with job boards and aggregators left out;
  B. (only with --with-b) the same words, but only recruiting platforms (ATS). Not useful.
For each row it prints one line judging the best result, and writes every result to a CSV.
Nothing goes to the database and no page is fetched: only the search service is called, and it
only receives the title, company and city.

The key `LANGSEARCH_API_KEY` must be in the environment. Docker passes it in from `.env`
(`env_file` in docker-compose.yml); this code never opens that file, and never prints the key.
Run it in Docker, with the experiments folder mounted:
    docker compose run --rm --no-deps -v "$PWD/experiments:/app/experiments" worker \
        /app/.venv/bin/python experiments/search_alerts.py
"""

import argparse
import csv
import logging
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from job_scout.apply_link.links import ATS_DOMAINS, BOARD_DOMAINS
from job_scout.apply_link.search import (
    KEY_VARIABLE,
    Outcome,
    SearchResult,
    build_payload,
    search,
)
from job_scout.apply_link.search import judge_result as judge
from job_scout.http import HttpError

logger = logging.getLogger("search_alerts")


@dataclass(frozen=True)
class AlertRow:
    """One job from a LinkedIn alert email."""

    linkedin_job_id: str
    title: str
    company: str
    city: str


def read_rows(path: Path) -> list[AlertRow]:
    """Read the alert rows from a CSV with the columns of `AlertRow`."""
    with path.open(newline="", encoding="utf-8") as handle:
        return [AlertRow(**row) for row in csv.DictReader(handle)]


def build_query(row: AlertRow) -> str:
    """The words to search for: the alert's own title, company and city."""
    return f"{row.title} {row.company} {row.city}"


def payload_a(row: AlertRow) -> dict[str, Any]:
    """Search A: the alert's words, with job boards and aggregators left out."""
    return build_payload(build_query(row), exclude=BOARD_DOMAINS)


def _searches(row: AlertRow, *, with_b: bool) -> dict[str, dict[str, Any]]:
    searches = {"A: boards left out": payload_a(row)}
    if with_b:
        searches["B: recruiting platforms only"] = build_payload(
            build_query(row), include=ATS_DOMAINS
        )
    return searches


def judge_result(row: AlertRow, result: SearchResult) -> Outcome:
    """Mark every result of a search for one row and judge the best. Pure: no network."""
    return judge(row.title, row.company, result)


def run_search(
    client: httpx.Client, api_key: str, row: AlertRow, payload: dict[str, Any]
) -> Outcome:
    """Run one search for one row and judge its results.

    Raises:
        HttpError: As `search` does.
    """
    return judge_result(row, search(client, api_key, payload))


def result_records(row: AlertRow, label: str, outcome: Outcome) -> list[list[str]]:
    """One CSV record per result of a search, in the columns `write_results` writes."""
    return [
        [
            row.linkedin_job_id,
            label[0],
            str(rank),
            tag,
            "yes" if matched else "no",
            hit.domain,
            hit.title,
            hit.url,
        ]
        for rank, (hit, tag, matched) in enumerate(outcome.marked, 1)
    ]


def write_results(path: Path, records: list[list[str]]) -> None:
    """Write the result records, with a header row."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["linkedin_job_id", "search", "rank", "tag", "title_match", "domain", "title", "url"]
        )
        writer.writerows(records)


def main() -> int:
    """Run the searches for every row, one at a time. Returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--rows", type=Path, default=Path("experiments/alert_rows.csv"))
    parser.add_argument("--out", type=Path, default=Path("experiments/out/search_results.csv"))
    parser.add_argument("--with-b", action="store_true", help="also run search B (not useful)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    api_key = os.environ.get(KEY_VARIABLE)
    if not api_key:
        logger.error("No %s in the environment", KEY_VARIABLE)
        return 2

    rows = read_rows(args.rows)
    records: list[list[str]] = []
    verdicts: Counter[tuple[str, str]] = Counter()
    tokens = 0
    exit_code = 0
    with httpx.Client() as client:
        for number, row in enumerate(rows, 1):
            for label, payload in _searches(row, with_b=args.with_b).items():
                try:
                    outcome = run_search(client, api_key, row, payload)
                except HttpError as error:
                    if error.status == 429:  # a limit was hit: more calls would only fail
                        logger.error("Limit reached (429), stopping. %s", error.reason)
                        exit_code = 1
                        break
                    logger.warning("%s failed: %s", label, error.reason)
                    continue
                tokens += outcome.tokens
                records += result_records(row, label, outcome)
                verdicts[(label[0], outcome.verdict)] += 1
                print(
                    f"[{number}/{len(rows)}] {label[0]} {outcome.verdict:12} "
                    f"{row.company[:30]:30} {outcome.url}"
                )
            if exit_code:
                break

    write_results(args.out, records)
    print("\nHow the best result of each search was judged:")
    for (label, verdict), count in sorted(verdicts.items()):
        print(f"  search {label}: {verdict:12} {count}")
    print(f"\nTokens used by these searches: {tokens}. Every result is in {args.out}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
