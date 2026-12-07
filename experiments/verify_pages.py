r"""Experiment: do the pages our searches found really hold the job?

For each job, the best employer-looking result of the earlier searches (`out/*_results.csv`) is
opened ONCE, and the page is judged: is it live, is it still open, do its title, company and city
match the job, how can one apply (an Apply link, an application form with a file upload, an
email address), does it carry structured `JobPosting` data. The
robots.txt of each site is read first and a page it disallows is skipped. Requests are one
second apart, and two answers of 429 stop the run. The search service is not called: only the
pages are opened. Nothing goes to the database, and only counts are printed. The table of
results (one line per job) is written to a CSV in `out/`, which Git ignores.

Needs no variables. Run it in Docker with the experiments folder mounted:
    docker compose run --rm --no-deps -v "$PWD/experiments:/app/experiments" worker \
        /app/.venv/bin/python experiments/verify_pages.py
Add `--skip-join` to leave out the JOIN pages, `--limit 10` to try a few first.
Run the tests with: uv run pytest experiments
"""

import argparse
import csv
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from job_scout.apply_link.judge import judge
from job_scout.apply_link.web import (
    MAX_BYTES,
    PAUSE_SECONDS,
    Robots,
)

HERE = Path(__file__).parent
USER_AGENT = "job-scout-experiment/0.1 (personal project; one page per job)"
_VENDOR_HOSTS = (
    ("recruitee.com", "recruitee"), ("ashbyhq.com", "ashby"), ("greenhouse.io", "greenhouse"),
    ("lever.co", "lever"), ("smartrecruiters.com", "smartrecruiters"), ("personio", "personio"),
    ("workable.com", "workable"), ("teamtailor.com", "teamtailor"), ("bamboohr.com", "bamboohr"),
)  # fmt: skip


def vendor_of(url: str) -> str:
    """Name the hiring system a page is on, or 'own domain'."""
    host = (urlparse(url).hostname or "").lower()
    if host == "join.com" or host.endswith(".join.com"):
        return "join"
    for part, name in _VENDOR_HOSTS:
        if part in host:
            return name
    return "own domain"


def check(client: httpx.Client, robots: Robots, job: dict[str, str], skip_join: bool) -> dict:
    """Open the job's candidate page once and judge it."""
    row: dict[str, Any] = {
        "id": job["id"],
        "origin": job["origin"],
        "vendor": vendor_of(job["url"]),
        "status": None,
    }
    if skip_join and row["vendor"] == "join":
        return row | {"verdict": "skipped: JOIN left out"}
    allowed = robots.allows(job["url"])
    if allowed is None:
        return row | {"verdict": "skipped: robots.txt unreadable"}
    if not allowed:
        return row | {"verdict": "skipped: robots.txt disallows"}
    try:
        with client.stream("GET", job["url"]) as response:
            row["status"] = response.status_code
            body = b""
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    break
            final_url = str(response.url)
    except httpx.HTTPError as error:
        return row | {"verdict": f"error: {type(error).__name__}"}
    if row["status"] == 429:
        return row | {"verdict": "rate limited"}
    if row["status"] != 200:
        return row | {"verdict": f"dead: HTTP {row['status']}"}
    return row | judge(job, body.decode("utf-8", errors="replace"), final_url)


def candidates(
    out_dir: Path = HERE / "out", rows_dir: Path = HERE, origins: Sequence[str] | None = None
) -> list[dict[str, str]]:
    """The best employer-looking result of each job, from the earlier search runs.

    A result counts when it is tagged as a hiring system or as the company's name, and its
    title matched. The best is the one ranked first. By default the two sources of the first
    experiments are read, from where those runs left them; with `origins`, each one is read
    from `<origin>_results.csv` in `out_dir` and `<origin>_rows.csv` in `rows_dir`.
    """
    if origins is None:
        sets = [
            ("arbeitnow", out_dir / "arbeitnow_results.csv", rows_dir / "arbeitnow_rows.csv"),
            ("linkedin", out_dir / "linkedin_results.csv", out_dir / "linkedin_rows.csv"),
        ]
    else:
        sets = [
            (origin, out_dir / f"{origin}_results.csv", rows_dir / f"{origin}_rows.csv")
            for origin in origins
        ]
    found: list[dict[str, str]] = []
    for origin, results_file, rows_file in sets:
        with open(rows_file, newline="") as handle:
            jobs = {row["linkedin_job_id"]: row for row in csv.DictReader(handle)}
        with open(results_file, newline="") as handle:
            results = sorted(
                csv.DictReader(handle), key=lambda r: (r["linkedin_job_id"], int(r["rank"]))
            )
        best: dict[str, dict[str, str]] = {}
        for result in results:
            job_id = result["linkedin_job_id"]
            if result["tag"] in ("ATS", "NAME") and result["title_match"] == "yes":
                best.setdefault(job_id, result)
        for job_id, result in best.items():
            job = jobs.get(job_id, {})
            found.append(
                {
                    "id": job_id,
                    "origin": origin,
                    "url": result["url"],
                    "title": job.get("title", ""),
                    "company": job.get("company", ""),
                    "city": job.get("city", ""),
                }
            )
    return found


def summary(rows: list[dict[str, Any]]) -> str:
    """The counts to read: how many pages were opened and how many were the right job."""
    opened = [row for row in rows if not row["verdict"].startswith("skipped")]
    lines = [f"jobs with a candidate page: {len(rows)} | opened: {len(opened)}"]
    skipped = Counter(row["verdict"] for row in rows if row["verdict"].startswith("skipped"))
    lines += [f"  {count} {reason}" for reason, count in skipped.items()]
    lines.append("\nverdicts of the pages opened:")
    lines += [f"  {n:3d}  {v}" for v, n in Counter(r["verdict"] for r in opened).most_common()]
    for label, key in (("source", "origin"), ("where the page is", "vendor")):
        lines.append(f"\nverified by {label}:")
        for value in sorted({row[key] for row in opened}):
            mine = [row for row in opened if row[key] == value]
            good = [row for row in mine if row["verdict"].startswith("VERIFIED")]
            lines.append(f"  {value:16s} opened {len(mine):3d}  verified {len(good):3d}")
    good = [row for row in opened if row["verdict"].startswith("VERIFIED")]
    lines.append(
        f"\namong the {len(good)} verified: JobPosting data {sum(r['jsonld'] for r in good)}, "
        f"its description {sum(r['ld_desc'] for r in good)}, city on the page "
        f"{sum(r['city_ok'] for r in good)}"
    )
    methods = Counter(method for r in good for method in r["apply_methods"].split("+"))
    lines.append(
        f"ways to apply on those pages (a page can offer several): link {methods['link']}, "
        f"application form {methods['form']}, email {methods['email']}, none {methods['none']}"
    )
    lines.append(
        f"pages with any form tag, the old and looser measure: {sum(r['form_tag'] for r in good)}"
    )
    return "\n".join(lines)


def main() -> None:
    """Open the candidate pages and print what came of it."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=HERE / "out" / "page_results.csv")
    parser.add_argument("--skip-join", action="store_true", help="leave the JOIN pages out")
    parser.add_argument("--limit", type=int, default=None, help="only the first N jobs")
    args = parser.parse_args()

    todo = candidates()[: args.limit]
    print(f"{len(todo)} jobs have a candidate page", flush=True)
    rows: list[dict[str, Any]] = []
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"}
    with httpx.Client(timeout=20, follow_redirects=True, headers=headers) as client:
        robots = Robots(client)
        limited = 0
        for number, job in enumerate(todo, 1):
            row = check(client, robots, job, args.skip_join)
            rows.append(row)
            print(
                f"{number:3d}/{len(todo)} {row['origin']:9s} {row['vendor']:16s} {row['verdict']}",
                flush=True,
            )
            if row["verdict"] == "rate limited":
                limited += 1
                if limited >= 2:
                    print("two answers of 429: stopping")
                    break
            if not row["verdict"].startswith("skipped"):
                time.sleep(PAUSE_SECONDS)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fields = sorted({key for row in rows for key in row})
    with open(args.out, "w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print("\n" + summary(rows))
    print(f"\nper-job table: {args.out}")


if __name__ == "__main__":
    main()
