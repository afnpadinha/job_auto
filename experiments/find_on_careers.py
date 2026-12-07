r"""Experiment: for each job whose page was not verified, find it on its company's careers page.

The jobs are the ones `verify_pages.py` did NOT confirm (a wrong page, a dead page, or no page at
all). For each company, the best careers result of `search_careers.py` is the starting page: a
company list on a hiring system first, else the company's own careers page, else its site.
  - A known hiring system (Recruitee, Greenhouse, Lever, Ashby, SmartRecruiters, Workable,
    Personio) is read through its public job list, one request.
  - Any other page is read as HTML: its links are the entries. It may lead one level further, to
    one hiring-system board it links to and up to three more job-list pages of the same site.
The job is looked for among the entries by title (city prefers one entry over another). The
entry found is opened and judged by the rules of `verify_pages.py`: "found" means the page is
VERIFIED, the right job and live.

Limits, to stay polite: at most `REQUEST_CAP` requests per company (robots.txt files are not
counted), one second between requests, a site that answered 429 twice is not asked again (the
others go on). HTML pages are opened
only if the site's robots.txt allows them; the documented public job lists of the hiring
systems are read without that check. Redirects are followed by hand, at most five, and an
address that is not public (localhost, a private IP) is never requested. Pages that need
JavaScript are not rendered: they count as "could not read". No search service is called, nothing
goes to the database, and only counts are printed. Run `verify_pages.py` and `search_careers.py`
first: this reads their tables in `out/`.

Needs no variables. Run it in Docker with the experiments folder mounted:
    docker compose run --rm --no-deps -v "$PWD/experiments:/app/experiments" worker \
        /app/.venv/bin/python experiments/find_on_careers.py
Add `--limit 10` to try a few companies first. Run the tests with: uv run pytest experiments
"""

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import httpx
from search_careers import company_key, read_companies, read_verified
from verify_pages import HERE, USER_AGENT

from job_scout.apply_link.careers import (
    FIELDS,
    FOUND,
    NOT_VERIFIED,
    UNREADABLE,
    Job,
    Start,
    search_company,
)
from job_scout.apply_link.search import START_ORDER
from job_scout.apply_link.web import (
    Fetcher,
    HostPacer,
    Robots,
)

# ---- which jobs, which companies -----------------------------------------------------------


def pick_start(results: list[dict[str, str]]) -> Start | None:
    """The page to begin on, from one company's search results (in rank order).

    A hiring-system board is better than the company's own careers page, which is better than
    its site. Anything else (aggregators, other companies) is not used.
    """
    for kind in START_ORDER:
        for result in results:
            if result["kind"] == kind:
                return Start(result["url"], kind)
    return None


def unsolved_jobs(rows_files: list[Path], verified: set[tuple[str, str]]) -> list[Job]:
    """The jobs of the row files that `verify_pages.py` did not confirm."""
    jobs: list[Job] = []
    for path in rows_files:
        # `<source>_rows.csv` names its source; any other file name is read as the alerts
        origin = (
            path.name.removesuffix("_rows.csv") if path.name.endswith("_rows.csv") else "linkedin"
        )
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                job_id = row["linkedin_job_id"]
                if (origin, job_id) not in verified:
                    board_url = (row.get("board_url") or "").strip()
                    jobs.append(
                        Job(job_id, origin, row["title"], row["company"], row["city"], board_url)
                    )
    return jobs


def read_search_results(path: Path) -> dict[int, list[dict[str, str]]]:
    """The careers search's results by company number, in rank order."""
    by_company: dict[int, list[dict[str, str]]] = defaultdict(list)
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            by_company[int(row["company_no"])].append(row)
    for results in by_company.values():
        results.sort(key=lambda row: int(row["rank"]))
    return by_company


def summary(rows: list[dict[str, Any]], verified_before: int, total_jobs: int) -> str:
    """The counts to read: what was found, and how, and why the rest was not."""
    found = [row for row in rows if row["outcome"] == FOUND]
    lines = [f"jobs not verified before: {len(rows)}", "\noutcome:"]
    lines += [f"  {n:3d}  {o}" for o, n in Counter(r["outcome"] for r in rows).most_common()]
    lines.append("\nfound by source:")
    for origin in sorted({row["origin"] for row in rows}):
        mine = [row for row in rows if row["origin"] == origin]
        lines.append(
            f"  {origin:10s} {sum(r['outcome'] == FOUND for r in mine):3d} of {len(mine):3d}"
        )
    lines.append("\nfound by how the careers page was read:")
    lines += [f"  {n:3d}  {r}" for r, n in Counter(r["route"] for r in found).most_common()]
    lines.append("\nthe page of a match that did not verify:")
    verdicts = Counter(r["page_verdict"] for r in rows if r["outcome"] == NOT_VERIFIED)
    lines += [f"  {n:3d}  {v}" for v, n in verdicts.most_common()]
    lines.append("\nwhy careers pages could not be read (first words of the remark):")
    notes = Counter(r["note"][:70] for r in rows if r["outcome"] == UNREADABLE)
    lines += [f"  {n:3d}  {note}" for note, n in notes.most_common(8)]
    lines.append(
        f"\namong the {len(found)} found: city on the page {sum(bool(r['city_ok']) for r in found)}"
        f", JobPosting data {sum(bool(r['jsonld']) for r in found)}, "
        f"ways to apply {dict(Counter(m for r in found for m in r['apply_methods'].split('+')))}"
    )
    lines.append(
        f"\nverified jobs: {verified_before} of {total_jobs} before, "
        f"{verified_before + len(found)} of {total_jobs} with this step"
    )
    return "\n".join(lines)


def main() -> int:
    """Look for every unverified job on its company's careers pages. Returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=HERE / "out" / "found_results.csv")
    parser.add_argument("--verified", type=Path, default=HERE / "out" / "page_results.csv")
    parser.add_argument("--careers", type=Path, default=HERE / "out" / "careers_results.csv")
    parser.add_argument("--limit", type=int, default=None, help="only the first N companies")
    args = parser.parse_args()

    verified = read_verified(args.verified)
    if verified is None or not args.careers.exists():
        print("Run verify_pages.py and search_careers.py first: their tables are missing.")
        return 2
    row_files = [HERE / "arbeitnow_rows.csv", HERE / "out" / "linkedin_rows.csv"]
    companies = read_companies(row_files)
    number_of = {company_key(company.name): n for n, company in enumerate(companies, 1)}
    results = read_search_results(args.careers)
    all_jobs = sum(len(company.job_keys) for company in companies)
    by_company: dict[str, list[Job]] = defaultdict(list)
    for job in unsolved_jobs(row_files, verified):
        by_company[company_key(job.company)].append(job)
    todo = list(by_company.items())[: args.limit]
    print(f"{sum(len(jobs) for _, jobs in todo)} jobs of {len(todo)} companies to look for")

    rows: list[dict[str, Any]] = []
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*"}
    with httpx.Client(timeout=20, headers=headers) as client:
        pacer = HostPacer()
        fetcher = Fetcher(client, Robots(client, pacer), pacer)
        for number, (key, jobs) in enumerate(todo, 1):
            start = pick_start(results.get(number_of[key], []))
            found = search_company(fetcher, key, start, jobs)
            rows += found
            for row in found:
                route = row["route"] or "-"
                print(
                    f"[{number}/{len(todo)}] {row['origin']:9s} {route:24s} {row['outcome']}",
                    flush=True,
                )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print("\n" + summary(rows, len(verified), all_jobs))
    print(f"\nper-job table: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
