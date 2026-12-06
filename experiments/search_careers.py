r"""Experiment: does searching "<company> careers" find the company's own careers page?

One search per company (not per job), with job boards and aggregators left out. The search
service only receives the company's name and the word "careers". Every result is labelled, and
the answer is compared with what we already know: for the jobs whose page the earlier searches
found (and `verify_pages.py` confirmed, when its table `out/page_results.csv` exists), the
careers result is correct when it points at the same hiring-system board or the same site.

The key `LANGSEARCH_API_KEY` must be in the environment. Docker passes it in from `.env`
(`env_file` in docker-compose.yml); this code never opens that file, and never prints the key.
Run it in Docker, with the experiments folder mounted:
    docker compose run --rm --no-deps -v "$PWD/experiments:/app/experiments" worker \
        /app/.venv/bin/python experiments/search_careers.py
Add `--limit 10` to try a few companies first. Run the tests with: uv run pytest experiments
"""

import argparse
import csv
import logging
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx
from careers_url import careers_url_from
from search_alerts import (
    ATS_DOMAINS,
    BOARD_DOMAINS,
    KEY_VARIABLE,
    Hit,
    build_payload,
    domain_of,
    on_domain,
    search,
    tag_hit,
)
from verify_pages import candidates, norm

from job_scout.http import HttpError

logger = logging.getLogger("search_careers")

HERE = Path(__file__).parent
# Words in a link or title that say "this is where the company lists its jobs".
CAREER_WORDS = re.compile(
    r"(?i)career|karriere|\bjobs?\b|stellen|join-us|work-with-us|vacanc|open-positions"
)
# Second-level labels that belong to the country, so the company's name is one label further left.
_COUNTRY_SECOND_LEVELS = {"co", "com", "org", "ac", "gov"}
# How far down the results a correct answer still counts as "near the top".
NEAR_THE_TOP = 3


@dataclass(frozen=True)
class Company:
    """One company, with the jobs we know it by."""

    name: str
    job_keys: tuple[tuple[str, str], ...]  # (origin, job id) of each of its jobs


def company_key(name: str) -> str:
    """The company's name as one comparable word list (case, accents and legal form ignored)."""
    return norm(name)


def kind_of(hit: Hit, company: str) -> str:
    """Label a result by where it is and what it looks like.

    Returns:
        'board' (a company's list on a hiring system), 'ats other' (a hiring system page with no
        company board in it), 'own careers page', 'own site' or 'other'.
    """
    tag = tag_hit(hit, company)
    if tag == "ATS":
        return "board" if careers_url_from(hit.url) else "ats other"
    if tag == "NAME":
        path = urlparse(hit.url).path
        return "own careers page" if CAREER_WORDS.search(path + " " + hit.title) else "own site"
    return "other"


def site_key(url: str) -> str | None:
    """What identifies the company's place on the web: its board on a hiring system, else its site.

    Two links with the same key are the same company's board or the same company's site.
    """
    host = domain_of(url)
    if not host:
        return None
    if on_domain(host, ATS_DOMAINS):
        board = careers_url_from(url)
        return board.lower() if board else None
    labels = host.split(".")
    keep = 3 if len(labels) >= 3 and labels[-2] in _COUNTRY_SECOND_LEVELS else 2
    return ".".join(labels[-keep:])


def read_companies(paths: list[Path]) -> list[Company]:
    """The distinct companies of the job rows, in order of first appearance."""
    names: dict[str, str] = {}
    jobs: dict[str, list[tuple[str, str]]] = {}
    for path in paths:
        origin = "arbeitnow" if "arbeitnow" in path.name else "linkedin"
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                key = company_key(row["company"])
                if not key:
                    continue
                names.setdefault(key, row["company"])
                jobs.setdefault(key, []).append((origin, row["linkedin_job_id"]))
    return [Company(names[key], tuple(found)) for key, found in jobs.items()]


def known_sites(
    candidate_pages: list[dict[str, str]], verified: set[tuple[str, str]] | None
) -> dict[str, set[str]]:
    """Per company, the sites of the pages the earlier searches found for its jobs.

    Args:
        candidate_pages: The best page of each job (see `verify_pages.candidates`).
        verified: The (origin, job id) pairs whose page was confirmed, or None to trust them all.
    """
    sites: dict[str, set[str]] = {}
    for page in candidate_pages:
        if verified is not None and (page["origin"], page["id"]) not in verified:
            continue
        key = site_key(page["url"])
        if key:
            sites.setdefault(company_key(page["company"]), set()).add(key)
    return sites


def read_verified(path: Path) -> set[tuple[str, str]] | None:
    """The jobs `verify_pages.py` confirmed, or None if its table does not exist."""
    if not path.exists():
        return None
    with path.open(newline="", encoding="utf-8") as handle:
        return {
            (row["origin"], row["id"])
            for row in csv.DictReader(handle)
            if row["verdict"].startswith("VERIFIED")
        }


def agreement(hits: list[Hit], known: set[str]) -> tuple[bool, bool]:
    """Whether the first result, and any of the first few, is a place we already know is right."""
    keys = [site_key(hit.url) for hit in hits[:NEAR_THE_TOP]]
    first = bool(keys) and keys[0] in known
    return first, any(key in known for key in keys if key)


def verdict_of(kinds: list[str]) -> str:
    """Sum up one company's results: did any of them lead to its jobs?"""
    if any(kind in ("board", "own careers page") for kind in kinds):
        return "careers page"
    if "own site" in kinds:
        return "company site only"
    return "none"


def result_records(number: int, hits: list[Hit], kinds: list[str]) -> list[list[str]]:
    """One record per result of a company's search, in the columns `write_results` writes."""
    return [
        [str(number), str(rank), kind, hit.domain, hit.title, hit.url, site_key(hit.url) or ""]
        for rank, (hit, kind) in enumerate(zip(hits, kinds, strict=True), 1)
    ]


def write_results(path: Path, records: list[list[str]]) -> None:
    """Write one line per result, with a header row."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["company_no", "rank", "kind", "domain", "title", "url", "site_key"])
        writer.writerows(records)


def summary(rows: list[dict]) -> str:
    """The counts to read, from one dict per company: verdict, top kind and agreement."""
    lines = [f"companies searched: {len(rows)}"]
    lines.append("\nbest result of each search:")
    lines += [f"  {n:3d}  {v}" for v, n in Counter(r["verdict"] for r in rows).most_common()]
    lines.append("\nkind of the first result:")
    lines += [f"  {n:3d}  {k}" for k, n in Counter(r["first_kind"] for r in rows).most_common()]
    known = [r for r in rows if r["known"]]
    lines.append(f"\ncompared with a page we already know ({len(known)} companies):")
    lines.append(f"  first result is the right place:        {sum(r['first_ok'] for r in known)}")
    lines.append(
        f"  right place within the first {NEAR_THE_TOP} results: {sum(r['near_ok'] for r in known)}"
    )
    return "\n".join(lines)


def main() -> int:
    """Run one search per company, one at a time. Returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=HERE / "out" / "careers_results.csv")
    parser.add_argument("--verified", type=Path, default=HERE / "out" / "page_results.csv")
    parser.add_argument("--limit", type=int, default=None, help="only the first N companies")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    api_key = os.environ.get(KEY_VARIABLE)
    if not api_key:
        logger.error("No %s in the environment", KEY_VARIABLE)
        return 2

    companies = read_companies([HERE / "arbeitnow_rows.csv", HERE / "out" / "linkedin_rows.csv"])[
        : args.limit
    ]
    verified = read_verified(args.verified)
    logger.info(
        "%s of the earlier pages are used as the truth",
        "the confirmed" if verified is not None else "all",
    )
    known = known_sites(candidates(), verified)

    records: list[list[str]] = []
    rows: list[dict] = []
    exit_code = 0
    with httpx.Client() as client:
        for number, company in enumerate(companies, 1):
            payload = build_payload(f"{company.name} careers", exclude=BOARD_DOMAINS)
            try:
                result = search(client, api_key, payload)
            except HttpError as error:
                if error.status == 429:  # a limit was hit: more calls would only fail
                    logger.error("Limit reached (429), stopping. %s", error.reason)
                    exit_code = 1
                    break
                logger.warning("search failed: %s", error.reason)
                continue
            kinds = [kind_of(hit, company.name) for hit in result.hits]
            right = known.get(company_key(company.name), set())
            first_ok, near_ok = agreement(result.hits, right)
            rows.append(
                {
                    "verdict": verdict_of(kinds),
                    "first_kind": kinds[0] if kinds else "no result",
                    "known": bool(right),
                    "first_ok": first_ok,
                    "near_ok": near_ok,
                }
            )
            records += result_records(number, result.hits, kinds)
            row = rows[-1]
            print(f"[{number}/{len(companies)}] {row['verdict']:18} first: {row['first_kind']}")

    write_results(args.out, records)
    print("\n" + summary(rows))
    print(f"\nEvery result is in {args.out}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
