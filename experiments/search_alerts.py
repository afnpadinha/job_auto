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
import re
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ValidationError

from job_scout.http import HttpError, request_json

logger = logging.getLogger("search_alerts")

SEARCH_URL = "https://api.langsearch.com/v1/web-search"
KEY_VARIABLE = "LANGSEARCH_API_KEY"
TITLE_SIMILARITY = 0.85  # how alike two titles must be to count as the same job
RESULTS_PER_SEARCH = 5  # each result carries a long text, and the text is what uses the allowance

# Job boards and aggregators: copies of a posting, not the employer's page. Left out of search A.
BOARD_DOMAINS = [
    "linkedin.com", "indeed.com", "glassdoor.com", "stepstone.at", "stepstone.de", "xing.com",
    "karriere.at", "kununu.com", "jooble.org", "adzuna.at", "builtin.com", "studysmarter.de",
    "hvcapital.com", "bankersbrain.ai",
]  # fmt: skip
# Recruiting platforms that host a company's own postings: the only places search B looks.
ATS_DOMAINS = [
    "smartrecruiters.com", "greenhouse.io", "lever.co", "ashbyhq.com", "personio.de",
    "personio.com", "workable.com", "recruitee.com", "join.com", "teamtailor.com",
    "myworkdayjobs.com", "successfactors.com", "successfactors.eu",
]  # fmt: skip


class _Page(BaseModel):
    name: str
    url: str


class _WebPages(BaseModel):
    value: list[_Page] = []


class _Data(BaseModel):
    webPages: _WebPages = _WebPages()  # noqa: N815 - the service's own field name


class _Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class _SearchResponse(BaseModel):
    data: _Data
    usage: _Usage = _Usage()


@dataclass(frozen=True)
class AlertRow:
    """One job from a LinkedIn alert email."""

    linkedin_job_id: str
    title: str
    company: str
    city: str


@dataclass(frozen=True)
class Hit:
    """One search result."""

    title: str
    url: str
    domain: str


@dataclass(frozen=True)
class SearchResult:
    """What one search returned and what it cost in tokens."""

    hits: list[Hit]
    tokens: int


def read_rows(path: Path) -> list[AlertRow]:
    """Read the alert rows from a CSV with the columns of `AlertRow`."""
    with path.open(newline="", encoding="utf-8") as handle:
        return [AlertRow(**row) for row in csv.DictReader(handle)]


def build_query(row: AlertRow) -> str:
    """The words to search for: the alert's own title, company and city."""
    return f"{row.title} {row.company} {row.city}"


def build_payload(
    query: str, *, include: list[str] | None = None, exclude: list[str] | None = None
) -> dict[str, Any]:
    """Build the request body. Domain filters are sent only when given."""
    payload: dict[str, Any] = {"query": query, "count": RESULTS_PER_SEARCH}
    if include:
        payload["includeDomains"] = include
    if exclude:
        payload["excludeDomains"] = exclude
    return payload


def domain_of(url: str) -> str:
    """The host of a link without a leading `www.`."""
    return (urlparse(url).hostname or "").removeprefix("www.")


def on_domain(domain: str, domains: list[str]) -> bool:
    """True if `domain` is one of `domains` or a subdomain of one of them."""
    # The dot matters: "notlever.co" must not count as "lever.co".
    return any(domain == d or domain.endswith("." + d) for d in domains)


def _letters(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def tag_hit(hit: Hit, company: str) -> str:
    """Label a result: ATS (a recruiting platform), NAME (the company's name is in the domain)."""
    if on_domain(hit.domain, ATS_DOMAINS):
        return "ATS"
    first_word = _letters(company.split()[0]) if company.split() else ""
    return "NAME" if first_word and first_word in _letters(hit.domain) else "other"


def search(client: httpx.Client, api_key: str, payload: dict[str, Any]) -> SearchResult:
    """Run one search.

    Raises:
        HttpError: If the call fails, the status is an error (429 means a limit was reached),
            or the answer does not have the expected shape.
    """
    answer = request_json(
        client, "POST", SEARCH_URL, json=payload, headers={"Authorization": f"Bearer {api_key}"}
    )
    try:
        parsed = _SearchResponse.model_validate(answer)
    except ValidationError as error:
        raise HttpError(
            "bad_response", f"unexpected answer from the search service ({error.error_count()})"
        ) from error
    hits = [Hit(p.name, p.url, domain_of(p.url)) for p in parsed.data.webPages.value]
    return SearchResult(hits, parsed.usage.input_tokens + parsed.usage.output_tokens)


def title_matches(wanted: str, found: str) -> bool:
    """True if a result's title is the alert's title, ignoring case, spacing and a site suffix."""
    wanted_letters, found_letters = _letters(wanted), _letters(found)
    if not wanted_letters or not found_letters:
        return False
    # Result titles add the company or site ("... | SmartRecruiters"), so containment counts.
    if wanted_letters in found_letters:
        return True
    return SequenceMatcher(None, wanted_letters, found_letters).ratio() >= TITLE_SIMILARITY


def judge(marked: list[tuple[Hit, str, bool]]) -> tuple[str, str]:
    """Sum up one search: how good is the best result, and which link is it.

    Args:
        marked: Each result with its tag (see `tag_hit`) and whether its title matched.

    Returns:
        (verdict, url). The verdict is "found" (employer's page, same title), "company only"
        (employer's page, other title), "board only" (same title, but on some other site) or
        "none". The url is empty for "none".
    """
    for verdict, wanted_employer, wanted_match in [
        ("found", True, True),
        ("company only", True, False),
        ("board only", False, True),
    ]:
        for hit, tag, matched in marked:
            if (tag != "other") == wanted_employer and matched == wanted_match:
                return verdict, hit.url
    return "none", ""


@dataclass(frozen=True)
class Outcome:
    """One search for one row: every result marked, the verdict on the best one, the cost."""

    marked: list[tuple[Hit, str, bool]]  # each hit with its tag and whether its title matched
    verdict: str
    url: str
    tokens: int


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
    marked = [
        (hit, tag_hit(hit, row.company), title_matches(row.title, hit.title)) for hit in result.hits
    ]
    verdict, url = judge(marked)
    return Outcome(marked, verdict, url, result.tokens)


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
