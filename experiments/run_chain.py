r"""Experiment: the whole search chain on one set of jobs, and several runs side by side.

The chain, in order, each step seeing only the jobs the earlier ones left unsolved:
  1. job search      title + company + city, job boards left out (`search_alerts.py`);
  2. page check      open the best result of each job and judge it (`verify_pages.py`);
  3. careers search  "<company> careers", for the companies of the unsolved jobs only
                     (`search_careers.py`);
  4. careers page    read the company's job list or links, find the job, open it and judge it
                     (`find_on_careers.py`).
A job is solved when its page is VERIFIED: the right job, live. Every step reuses the code of the
script it is named after. Nothing goes to the database.

A data set is a folder `out/chain/<name>/` holding `arbeitnow_rows.csv` and `linkedin_rows.csv`
(columns `linkedin_job_id`, `title`, `company`, `city`), then the table each step writes, then
`chain_results.csv`: one line per job. Each step saves its work after every item: if a search
service answers 429 and the run stops, the same command continues where it stopped. A step whose
table exists is not run again (`--redo` deletes the tables, not the rows).

Commands (run them in Docker with the experiments folder mounted, as the other scripts; the
search key `LANGSEARCH_API_KEY` comes from the environment, nothing here opens `.env`):
    run_chain.py all [--limit N] [--skip-alerts]
                                        everything in one go: the earlier run, the old jobs live,
                                        the new data live, and the report (--limit: a small trial)
    run_chain.py saved                  the earlier run, from the tables that exist: no requests
    run_chain.py run NAME [--arbeitnow-rows FILE] [--linkedin-rows FILE] [--redo]
                                        run the chain live; the row files are copied into the folder
    run_chain.py report                 print every data set side by side
Run the tests with: uv run pytest experiments
"""

import argparse
import csv
import json
import logging
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from check_mailbox import EMAIL_VARIABLE, PASSWORD_VARIABLE, MailboxError, settings_from_environment
from find_on_careers import (
    FIELDS as FOUND_FIELDS,
)
from find_on_careers import (
    FOUND,
    NO_START,
    NOT_LISTED,
    NOT_VERIFIED,
    UNREADABLE,
    Fetcher,
    Job,
    pick_start,
    read_search_results,
    search_company,
    unsolved_jobs,
)
from fresh_arbeitnow_rows import DEFAULT_LIMIT as NEW_ROWS
from fresh_arbeitnow_rows import run as fetch_new_arbeitnow
from read_alerts import DEFAULT_LIMIT as ALERT_EMAILS
from read_alerts import collect, read_messages
from read_alerts import write_rows as write_alert_rows
from search_alerts import (
    BOARD_DOMAINS,
    KEY_VARIABLE,
    AlertRow,
    SearchResult,
    build_payload,
    judge_result,
    payload_a,
    search,
    write_results,
)
from search_alerts import result_records as job_result_records
from search_careers import company_key, kind_of, read_companies, read_verified
from search_careers import result_records as careers_records
from search_careers import write_results as write_careers_results
from verify_pages import HERE, PAUSE_SECONDS, USER_AGENT, Robots, candidates, check

from job_scout.http import HttpError
from job_scout.sources.linkedin import AlertJob

logger = logging.getLogger("run_chain")

CHAIN_DIR = HERE / "out" / "chain"
ORIGINS = ("arbeitnow", "linkedin")
JOB_SEARCH_LABEL = "A: boards left out"
SOLVED_BY_SEARCH = "job search + page check"
SOLVED_BY_CAREERS = "careers page"
NOT_LOOKED_FOR = "not looked for"
NOT_MEASURED = "not measured"
# The order the reasons are shown in.
REASONS = [NO_START, NOT_LISTED, UNREADABLE, NOT_VERIFIED, NOT_LOOKED_FOR]
CHAIN_FIELDS = [
    "origin", "id", "company", "title", "solved_by", "final_url", "job_search", "why_not",
    "apply", "apply_methods",
]  # fmt: skip

Searcher = Callable[[dict[str, Any]], SearchResult]


# ---- the files of one data set -------------------------------------------------------------


def rows_path(folder: Path, origin: str) -> Path:
    """Where a data set keeps the jobs of one origin."""
    return folder / f"{origin}_rows.csv"


def results_path(folder: Path, origin: str) -> Path:
    """Where step 1 writes the search results of one origin."""
    return folder / f"{origin}_results.csv"


def prepare(folder: Path, arbeitnow_rows: Path | None, linkedin_rows: Path | None) -> None:
    """Make the folder of a data set, with a rows file for each origin.

    A given file is copied in unless the folder already has one, so a later run never changes
    the jobs of the earlier steps. An origin with no file gets an empty one (just the header).
    """
    folder.mkdir(parents=True, exist_ok=True)
    for origin, source in (("arbeitnow", arbeitnow_rows), ("linkedin", linkedin_rows)):
        target = rows_path(folder, origin)
        if source is not None and not target.exists():
            shutil.copyfile(source, target)
        if not target.exists():
            target.write_text("linkedin_job_id,title,company,city\n", encoding="utf-8")


def read_jobs(folder: Path, limit: int | None = None) -> list[Job]:
    """The jobs of a data set, arbeitnow rows first; with `limit`, the first N of each origin."""
    jobs = unsolved_jobs([rows_path(folder, origin) for origin in ORIGINS], set())
    if limit is None:
        return jobs
    return [job for origin in ORIGINS for job in [j for j in jobs if j.origin == origin][:limit]]


def read_table(path: Path) -> list[dict[str, str]]:
    """A table written by one of the steps, as one dict per line."""
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_table(path: Path, rows: list[dict[str, Any]], fields: list[str] | None = None) -> None:
    """Write dicts as a table; without `fields`, the columns of all the rows, sorted."""
    names = fields or sorted({key for row in rows for key in row})
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=names, extrasaction="ignore", restval="")
        writer.writeheader()
        writer.writerows(rows)


class Progress:
    """What a step has done so far, kept in a file after every item so a cut run can go on."""

    def __init__(self, path: Path) -> None:
        """Use this file; it does not have to exist."""
        self.path = path

    def load(self) -> dict[str, Any]:
        """The items done so far, by key. A half-written last line is ignored."""
        done: dict[str, Any] = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                done[item["key"]] = item["value"]
        return done

    def add(self, key: str, value: Any) -> None:
        """Remember one more item."""
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"key": key, "value": value}) + "\n")

    def clear(self) -> None:
        """Forget everything: the step is complete and its table is written."""
        self.path.unlink(missing_ok=True)


# ---- the four steps ------------------------------------------------------------------------


def job_search(folder: Path, jobs: list[Job], searcher: Searcher) -> bool:
    """Step 1: search each job. Returns False if a limit stopped it (run again to go on)."""
    progress = Progress(folder / "job_search.partial.jsonl")
    done = progress.load()
    for number, job in enumerate(jobs, 1):
        key = f"{job.origin}:{job.id}"
        if key in done:
            continue
        row = AlertRow(job.id, job.title, job.company, job.city)
        try:
            result = searcher(payload_a(row))
        except HttpError as error:
            if error.status == 429:
                logger.error("Limit reached (429), stopping the job search. %s", error.reason)
                return False
            logger.warning("job search failed for %s: %s", job.company, error.reason)
            continue
        outcome = judge_result(row, result)
        done[key] = job_result_records(row, JOB_SEARCH_LABEL, outcome)
        progress.add(key, done[key])
        print(f"[1: {number}/{len(jobs)}] {outcome.verdict:12} {job.company[:30]}", flush=True)
    for origin in ORIGINS:
        records = [
            record
            for job in jobs
            if job.origin == origin
            for record in done.get(f"{origin}:{job.id}", [])
        ]
        write_results(results_path(folder, origin), records)
    progress.clear()
    return True


def page_check(folder: Path, client: httpx.Client, pause: float = PAUSE_SECONDS) -> bool:
    """Step 2: open the best result of each job and judge it. False if a limit stopped it."""
    progress = Progress(folder / "page_check.partial.jsonl")
    done = progress.load()
    todo = candidates(out_dir=folder, rows_dir=folder)
    robots = Robots(client, pause=pause)
    limited = 0
    for number, job in enumerate(todo, 1):
        key = f"{job['origin']}:{job['id']}"
        if key in done:
            continue
        row = check(client, robots, job, skip_join=False) | {"url": job["url"]}
        done[key] = row
        progress.add(key, row)
        print(f"[2: {number}/{len(todo)}] {row['origin']:9} {row['verdict']}", flush=True)
        if row["verdict"] == "rate limited":
            limited += 1
            if limited >= 2:
                logger.error("Two answers of 429, stopping the page check.")
                return False
        if not row["verdict"].startswith("skipped"):
            time.sleep(pause)
    write_table(folder / "page_results.csv", [done[f"{j['origin']}:{j['id']}"] for j in todo])
    progress.clear()
    return True


def _unsolved(folder: Path, jobs: list[Job]) -> list[Job]:
    verified = read_verified(folder / "page_results.csv") or set()
    return [job for job in jobs if (job.origin, job.id) not in verified]


def careers_search(folder: Path, jobs: list[Job], searcher: Searcher) -> bool:
    """Step 3: search "<company> careers" for the companies of the unsolved jobs only."""
    progress = Progress(folder / "careers_search.partial.jsonl")
    done = progress.load()
    companies = read_companies([rows_path(folder, origin) for origin in ORIGINS])
    number_of = {company_key(company.name): n for n, company in enumerate(companies, 1)}
    wanted = list(dict.fromkeys(company_key(job.company) for job in _unsolved(folder, jobs)))
    for position, key in enumerate(wanted, 1):
        number = number_of[key]
        if str(number) in done:
            continue
        name = companies[number - 1].name
        try:
            result = searcher(build_payload(f"{name} careers", exclude=BOARD_DOMAINS))
        except HttpError as error:
            if error.status == 429:
                logger.error("Limit reached (429), stopping the careers search. %s", error.reason)
                return False
            logger.warning("careers search failed for %s: %s", name, error.reason)
            continue
        kinds = [kind_of(hit, name) for hit in result.hits]
        done[str(number)] = careers_records(number, result.hits, kinds)
        progress.add(str(number), done[str(number)])
        print(f"[3: {position}/{len(wanted)}] {kinds[0] if kinds else 'no result':18} {name[:30]}")
    records = [record for number in sorted(done, key=int) for record in done[number]]
    write_careers_results(folder / "careers_results.csv", records)
    progress.clear()
    return True


def careers_find(folder: Path, jobs: list[Job], fetcher: Fetcher) -> bool:
    """Step 4: look for each unsolved job on its company's careers pages."""
    progress = Progress(folder / "careers_find.partial.jsonl")
    done = progress.load()
    companies = read_companies([rows_path(folder, origin) for origin in ORIGINS])
    number_of = {company_key(company.name): n for n, company in enumerate(companies, 1)}
    results = read_search_results(folder / "careers_results.csv")
    by_company: dict[str, list[Job]] = {}
    for job in _unsolved(folder, jobs):
        by_company.setdefault(company_key(job.company), []).append(job)
    for position, (key, company_jobs) in enumerate(by_company.items(), 1):
        if key in done:
            continue
        start = pick_start(results.get(number_of[key], []))
        done[key] = search_company(fetcher, key, start, company_jobs)
        progress.add(key, done[key])
        outcomes = ", ".join(row["outcome"][:12] for row in done[key])
        name = companies[number_of[key] - 1].name
        print(f"[4: {position}/{len(by_company)}] {name[:30]}: {outcomes}")
        if fetcher.stopped:
            logger.error("Two answers of 429, stopping the careers pages.")
            return False
    write_table(
        folder / "found_results.csv", [row for rows in done.values() for row in rows], FOUND_FIELDS
    )
    progress.clear()
    return True


# ---- the answer for each job, and the report -----------------------------------------------


def chain_rows(
    jobs: list[Job], page_rows: list[dict[str, str]], found_rows: list[dict[str, str]]
) -> list[dict[str, str]]:
    """One line per job: which step solved it, with which link, or why none did."""
    pages = {(row["origin"], row["id"]): row for row in page_rows}
    found = {(row["origin"], row["id"]): row for row in found_rows}
    lines = []
    for job in jobs:
        page = pages.get((job.origin, job.id))
        match = found.get((job.origin, job.id))
        line = {
            "origin": job.origin,
            "id": job.id,
            "company": job.company,
            "title": job.title,
            "solved_by": "",
            "final_url": "",
            "job_search": page["verdict"] if page else "no page from the job search",
            "why_not": "",
            "apply": "",
            "apply_methods": "",
        }
        if page and page["verdict"].startswith("VERIFIED"):
            line |= {
                "solved_by": SOLVED_BY_SEARCH,
                "final_url": page.get("url", ""),
                "apply": page.get("apply", ""),
                "apply_methods": page.get("apply_methods") or NOT_MEASURED,
            }
        elif match and match["outcome"] == FOUND:
            line |= {
                "solved_by": SOLVED_BY_CAREERS,
                "final_url": match["found_url"],
                "apply": match.get("apply", ""),
                "apply_methods": match.get("apply_methods") or NOT_MEASURED,
            }
        else:
            line["why_not"] = match["outcome"] if match else NOT_LOOKED_FOR
        lines.append(line)
    return lines


def saved_rows(folder: Path, page_results: Path, found_results: Path) -> list[dict[str, str]]:
    """The earlier run's answer, built from the tables its steps left (no requests)."""
    return chain_rows(read_jobs(folder), read_table(page_results), read_table(found_results))


def _share(count: int, total: int) -> str:
    return f"{count} ({count / total:.0%})" if total else "0"


def report(datasets: dict[str, list[dict[str, str]]]) -> str:
    """The numbers of every data set side by side, one column each."""
    names = list(datasets)
    lines: list[tuple[str, list[str]]] = []

    def add(label: str, make: Callable[[list[dict[str, str]]], str]) -> None:
        lines.append((label, [make(datasets[name]) for name in names]))

    def solved(rows: list[dict[str, str]], by: str | None = None) -> list[dict[str, str]]:
        return [r for r in rows if (r["solved_by"] == by if by else r["solved_by"])]

    add("jobs", lambda rows: str(len(rows)))
    add(
        "solved by the job search + page check",
        lambda r: _share(len(solved(r, SOLVED_BY_SEARCH)), len(r)),
    )
    add("solved by the careers page", lambda r: _share(len(solved(r, SOLVED_BY_CAREERS)), len(r)))
    add("TOTAL verified", lambda r: _share(len(solved(r)), len(r)))
    for origin in ORIGINS:
        add(
            f"   {origin}",
            lambda r, origin=origin: (
                f"{len(solved([x for x in r if x['origin'] == origin]))} of "
                f"{len([x for x in r if x['origin'] == origin])}"
            ),
        )
    lines.append(("not solved, and why:", [""] * len(names)))
    for reason in REASONS:
        add(f"   {reason}", lambda r, reason=reason: str(sum(x["why_not"] == reason for x in r)))
    lines.append(("ways to apply, on the verified jobs:", [""] * len(names)))
    for method in ("link", "form", "email", "none", NOT_MEASURED):
        add(
            f"   {method}",
            lambda r, method=method: str(
                sum(method in x["apply_methods"].split("+") for x in solved(r))
            ),
        )
    width = max(len(label) for label, _ in lines)
    column = max([len(name) for name in names] + [12])
    header = " " * width + "  " + "".join(f"{name:>{column + 2}}" for name in names)
    body = [
        f"{label:<{width}}  " + "".join(f"{value:>{column + 2}}" for value in values)
        for label, values in lines
    ]
    return "\n".join([header, *body])


def chain_report(chain_dir: Path = CHAIN_DIR) -> str:
    """The report of every data set that has a `chain_results.csv`; saved, old and new first."""
    found = {p.parent.name: p for p in chain_dir.glob("*/chain_results.csv")}
    order = [n for n in ("saved", "old", "new") if n in found]
    order += sorted(n for n in found if n not in order)
    if not order:
        return "no data set has finished yet"
    return report({name: read_table(found[name]) for name in order})


# ---- the commands --------------------------------------------------------------------------


def make_searcher(client: httpx.Client, api_key: str) -> Searcher:
    """A function that runs one search of the search service."""
    return lambda payload: search(client, api_key, payload)


def run(
    folder: Path,
    searcher: Searcher | None,
    page_client: httpx.Client,
    fetch_client: httpx.Client,
    *,
    redo: bool = False,
    limit: int | None = None,
    pause: float = PAUSE_SECONDS,
) -> int:
    """Run the four steps on one data set, skipping those already done. Returns the exit code.

    0 when all four finished, 1 when a limit stopped one (run the same command again),
    2 when a search step has to run and there is no search function (no key).
    """
    if redo:
        for name in (
            *(results_path(folder, origin).name for origin in ORIGINS),
            "page_results.csv", "careers_results.csv", "found_results.csv", "chain_results.csv",
        ):  # fmt: skip
            (folder / name).unlink(missing_ok=True)
        for partial in folder.glob("*.partial.jsonl"):
            partial.unlink()
    jobs = read_jobs(folder, limit)
    if not jobs:
        logger.error("%s has no jobs", folder)
        return 2
    needs_search = (
        not all(results_path(folder, o).exists() for o in ORIGINS)
        or not (folder / "careers_results.csv").exists()
    )
    if needs_search and searcher is None:
        logger.error("No %s in the environment", KEY_VARIABLE)
        return 2
    print(f"{len(jobs)} jobs in {folder.name}", flush=True)

    steps: list[tuple[Path, Callable[[], bool]]] = [
        (
            results_path(folder, ORIGINS[-1]),
            lambda: job_search(folder, jobs, searcher),
        ),
        (folder / "page_results.csv", lambda: page_check(folder, page_client, pause)),
        (
            folder / "careers_results.csv",
            lambda: careers_search(folder, jobs, searcher),
        ),
        (
            folder / "found_results.csv",
            lambda: careers_find(
                folder, jobs, Fetcher(fetch_client, Robots(fetch_client, pause=pause), pause=pause)
            ),
        ),
    ]
    for output, step in steps:
        if output.exists():
            continue
        if not step():
            return 1
    write_table(
        folder / "chain_results.csv",
        chain_rows(
            jobs, read_table(folder / "page_results.csv"), read_table(folder / "found_results.csv")
        ),
        CHAIN_FIELDS,
    )
    return 0


# ---- everything in one command -------------------------------------------------------------


@dataclass(frozen=True)
class Inputs:
    """The files of the earlier run: the old jobs and the tables its steps left."""

    arbeitnow_rows: Path = HERE / "arbeitnow_rows.csv"
    linkedin_rows: Path = HERE / "out" / "linkedin_rows.csv"
    page_results: Path = HERE / "out" / "page_results.csv"
    found_results: Path = HERE / "out" / "found_results.csv"

    def have_jobs(self) -> bool:
        """Whether there are old jobs to run again."""
        return self.arbeitnow_rows.exists() or self.linkedin_rows.exists()

    def have_tables(self) -> bool:
        """Whether the earlier run left the tables the `saved` column is built from."""
        return self.page_results.exists() and self.found_results.exists()


def mailbox_alerts() -> list[AlertJob] | None:
    """The jobs of the newest alert emails, or None if there are no mailbox settings.

    Raises:
        MailboxError: If the mailbox cannot be read.
    """
    settings = settings_from_environment()
    if settings is None:
        return None
    return collect(read_messages(settings, ALERT_EMAILS)).jobs


def new_data(
    client: httpx.Client,
    old: Path,
    new: Path,
    limit: int | None,
    alerts: Callable[[], list[AlertJob] | None] | None,
) -> int:
    """Make the rows of the new data set: fresh Arbeitnow postings, and new alert jobs.

    Rows that already exist are kept, so running again continues the same data set. Postings and
    alert jobs already in the old data set are not taken. LinkedIn is left out, with a message,
    if `alerts` is None or the mailbox gives nothing. Returns the exit code.
    """
    new.mkdir(parents=True, exist_ok=True)
    arbeitnow = rows_path(new, "arbeitnow")
    if not arbeitnow.exists():
        known = rows_path(old, "arbeitnow")
        code = fetch_new_arbeitnow(
            client, arbeitnow, limit or NEW_ROWS, overwrite=False, known_file=known
        )
        if code:
            return code
    linkedin = rows_path(new, "linkedin")
    if linkedin.exists():
        return 0
    if alerts is None:
        print("LinkedIn is left out of the new data (--skip-alerts).")
        return 0
    try:
        found = alerts()
    except MailboxError as error:
        logger.error("LinkedIn is left out of the new data: %s", error)
        return 0
    if found is None:
        print(f"LinkedIn is left out of the new data: no {EMAIL_VARIABLE} or {PASSWORD_VARIABLE}.")
        return 0
    old_jobs = read_jobs(old) if rows_path(old, "linkedin").exists() else []
    old_ids = {job.id for job in old_jobs if job.origin == "linkedin"}
    fresh = [job for job in found if job.linkedin_job_id not in old_ids]
    write_alert_rows(linkedin, fresh)
    print(
        f"{len(fresh)} alert jobs are new ({len(found) - len(fresh)} were already in the old data)."
    )
    return 0


def run_all(
    searcher: Searcher | None,
    clients: tuple[httpx.Client, httpx.Client, httpx.Client],
    *,
    inputs: Inputs = Inputs(),
    chain_dir: Path = CHAIN_DIR,
    limit: int | None = None,
    alerts: Callable[[], list[AlertJob] | None] | None = None,
    pause: float = PAUSE_SECONDS,
) -> int:
    """The earlier run, the old jobs live, the new data live, and the report. Returns the exit code.

    Args:
        searcher: Runs one search, or None when there is no key.
        clients: One for the search service and Arbeitnow, one for pages, one for job lists.
        inputs: Where the earlier run's files are. Without old jobs only the new data runs.
        chain_dir: Where the data sets are kept.
        limit: Try it small: the first N jobs of each source, in folders ending in `-trial`
            so the trial never counts as a finished data set.
        alerts: Reads the new alert jobs, or None to leave LinkedIn out.
        pause: Seconds between requests to the same kind of page.

    Returns:
        0 when everything finished, 1 when a limit stopped a step (run the same command again).
    """
    search_client, page_client, fetch_client = clients
    suffix = "-trial" if limit else ""
    old, new = chain_dir / f"old{suffix}", chain_dir / f"new{suffix}"
    if inputs.have_jobs():
        if inputs.have_tables() and not limit:
            saved = chain_dir / "saved"
            prepare(saved, inputs.arbeitnow_rows, inputs.linkedin_rows)
            write_table(
                saved / "chain_results.csv",
                saved_rows(saved, inputs.page_results, inputs.found_results),
                CHAIN_FIELDS,
            )
            print("The earlier run is rebuilt from its tables.", flush=True)
        prepare(
            old,
            inputs.arbeitnow_rows if inputs.arbeitnow_rows.exists() else None,
            inputs.linkedin_rows if inputs.linkedin_rows.exists() else None,
        )
        code = run(old, searcher, page_client, fetch_client, limit=limit, pause=pause)
        if code:
            return code
    else:
        print("No earlier jobs found: only the new data runs.", flush=True)
    code = new_data(search_client, old, new, limit, alerts)
    if code:
        return code
    prepare(new, None, None)
    code = run(new, searcher, page_client, fetch_client, limit=limit, pause=pause)
    if code:
        return code
    print("\n" + chain_report(chain_dir))
    return 0


def main_all(args: argparse.Namespace) -> int:
    """The `all` command: build the clients and run everything. Returns the exit code."""
    api_key = os.environ.get(KEY_VARIABLE)
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*"}
    inputs = Inputs(arbeitnow_rows=args.old_arbeitnow_rows, linkedin_rows=args.old_linkedin_rows)
    with (
        httpx.Client(timeout=30) as search_client,
        httpx.Client(timeout=20, follow_redirects=True, headers=headers) as page_client,
        httpx.Client(timeout=20, headers=headers) as fetch_client,
    ):
        searcher = make_searcher(search_client, api_key) if api_key else None
        code = run_all(
            searcher,
            (search_client, page_client, fetch_client),
            inputs=inputs,
            limit=args.limit,
            alerts=None if args.skip_alerts else mailbox_alerts,
        )
    if code == 1:
        print("\nStopped by a limit. Run the same command again to go on.")
    return code


def main() -> int:
    """Run one of the commands. Returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run", help="run the chain live on one data set")
    runner.add_argument("name")
    runner.add_argument("--arbeitnow-rows", type=Path)
    runner.add_argument("--linkedin-rows", type=Path)
    runner.add_argument("--redo", action="store_true", help="delete the tables and start over")
    saved = commands.add_parser("saved", help="the earlier run, from the tables that exist")
    saved.add_argument("--arbeitnow-rows", type=Path, default=HERE / "arbeitnow_rows.csv")
    saved.add_argument("--linkedin-rows", type=Path, default=HERE / "out" / "linkedin_rows.csv")
    saved.add_argument("--page-results", type=Path, default=HERE / "out" / "page_results.csv")
    saved.add_argument("--found-results", type=Path, default=HERE / "out" / "found_results.csv")
    commands.add_parser("report", help="print every data set side by side")
    everything = commands.add_parser(
        "all", help="the earlier run, the old jobs live, the new data live, and the report"
    )
    everything.add_argument("--limit", type=int, help="a trial: the first N jobs of each source")
    everything.add_argument("--skip-alerts", action="store_true", help="leave LinkedIn out")
    everything.add_argument("--old-arbeitnow-rows", type=Path, default=Inputs.arbeitnow_rows)
    everything.add_argument("--old-linkedin-rows", type=Path, default=Inputs.linkedin_rows)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if args.command == "report":
        print(chain_report())
        return 0
    if args.command == "saved":
        folder = CHAIN_DIR / "saved"
        prepare(folder, args.arbeitnow_rows, args.linkedin_rows)
        write_table(
            folder / "chain_results.csv",
            saved_rows(folder, args.page_results, args.found_results),
            CHAIN_FIELDS,
        )
        print(chain_report())
        return 0
    if args.command == "all":
        return main_all(args)
    if args.name == "saved":
        logger.error("'saved' is the name of the earlier run: use another name")
        return 2
    folder = CHAIN_DIR / args.name
    prepare(folder, args.arbeitnow_rows, args.linkedin_rows)
    api_key = os.environ.get(KEY_VARIABLE)
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*"}
    with (
        httpx.Client(timeout=30) as search_client,
        httpx.Client(timeout=20, follow_redirects=True, headers=headers) as page_client,
        httpx.Client(timeout=20, headers=headers) as fetch_client,
    ):
        searcher = make_searcher(search_client, api_key) if api_key else None
        code = run(folder, searcher, page_client, fetch_client, redo=args.redo)
    if code == 1:
        print("\nStopped by a limit. Run the same command again to go on.")
    elif code == 0:
        print("\n" + chain_report())
    return code


if __name__ == "__main__":
    raise SystemExit(main())
