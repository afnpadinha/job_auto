"""Experiment: run the pipeline's own finder (`src/job_scout/apply_link/finder.py`) on a data set.

Reads the jobs of a data set of the chain (`out/chain/<name>/*_rows.csv`), runs the finder on all
of them with real requests (companies in parallel, a pause per host), writes
`finder_results.csv` in that folder and prints how many jobs each step solved. If the folder also
has the chain's `chain_results.csv`, the two answers are compared job by job. Nothing goes to the
database. Run it twice on the same data set and the second run asks the same sites again: it
keeps no progress.

The search steps need `LANGSEARCH_API_KEY` in the environment (Docker passes it from `.env`; this
code never opens that file). Without it only the board hop and the name guess run.
    docker compose run --build --rm --no-deps -v "$PWD/experiments:/app/experiments" worker \
        /app/.venv/bin/python experiments/run_finder.py new
Add `--limit 10` to try a few jobs of each source first. Run the tests with: uv run pytest
"""

import argparse
import logging
import os
import time
from collections import Counter
from pathlib import Path

import httpx
from run_chain import CHAIN_DIR, read_jobs, read_table, write_table

from job_scout.apply_link.careers import Job
from job_scout.apply_link.finder import MAX_WORKERS, Finder, Found, JobKey, key_of
from job_scout.apply_link.search import KEY_VARIABLE, Searcher, make_searcher
from job_scout.apply_link.web import PAUSE_SECONDS, HostPacer
from job_scout.http import USER_AGENT

logger = logging.getLogger("run_finder")

FIELDS = ["origin", "id", "company", "title", "solved_by", "final_url", "trail"]


def result_rows(jobs: list[Job], answers: dict[JobKey, Found]) -> list[dict[str, str]]:
    """One line per job: the step that found its link, the link, and what each step saw."""
    rows = []
    for job in jobs:
        answer = answers[key_of(job)]
        rows.append(
            {
                "origin": job.origin,
                "id": job.id,
                "company": job.company,
                "title": job.title,
                "solved_by": answer.by,
                "final_url": answer.url,
                "trail": "; ".join(f"{step}: {text}" for step, text in answer.trail.items()),
            }
        )
    return rows


def compare(rows: list[dict[str, str]], chain: list[dict[str, str]]) -> str:
    """How the finder's answers compare with the chain's, job by job."""
    before = {(row["origin"], row["id"]): bool(row["solved_by"]) for row in chain}
    now = {(row["origin"], row["id"]): bool(row["solved_by"]) for row in rows}
    shared = before.keys() & now.keys()
    both = sum(before[key] and now[key] for key in shared)
    only_chain = sum(before[key] and not now[key] for key in shared)
    only_finder = sum(now[key] and not before[key] for key in shared)
    return (
        f"Against the chain's own answer ({len(shared)} jobs in both): "
        f"both found {both}, only the chain {only_chain}, only the finder {only_finder}."
    )


def summary(rows: list[dict[str, str]], seconds: float) -> str:
    """Counts: solved by step, solved by source, and the time it took."""
    by_step = Counter(row["solved_by"] or "no link" for row in rows)
    total = len(rows)
    solved = total - by_step["no link"]
    lines = [f"\n{solved} of {total} jobs have a link ({solved / total:.0%}) in {seconds:.0f} s"]
    lines += [f"  {count:4}  {step}" for step, count in by_step.most_common()]
    for origin in sorted({row["origin"] for row in rows}):
        mine = [row for row in rows if row["origin"] == origin]
        found = sum(bool(row["solved_by"]) for row in mine)
        lines.append(f"  {origin}: {found} of {len(mine)}")
    return "\n".join(lines)


def run(
    folder: Path,
    searcher: Searcher | None,
    client: httpx.Client,
    *,
    limit: int | None = None,
    workers: int = MAX_WORKERS,
    guess: bool = True,
    pause: float = PAUSE_SECONDS,
) -> list[dict[str, str]]:
    """Run the finder on a data set and write its table. Returns the table's lines."""
    jobs = read_jobs(folder, limit)
    print(f"{len(jobs)} jobs in {folder.name}", flush=True)
    started = time.monotonic()
    answers = Finder(client, searcher, pacer=HostPacer(pause), guess=guess).find_all(
        jobs, workers=workers
    )
    rows = result_rows(jobs, answers)
    write_table(folder / "finder_results.csv", rows, FIELDS)
    print(summary(rows, time.monotonic() - started))
    chain = folder / "chain_results.csv"
    if chain.exists():
        print(compare(rows, read_table(chain)))
    return rows


def main() -> int:
    """Run the finder on one data set. Returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("name", help="the data set: a folder of out/chain, such as old or new")
    parser.add_argument("--limit", type=int, help="the first N jobs of each source")
    parser.add_argument("--workers", type=int, default=MAX_WORKERS)
    parser.add_argument("--no-guess", action="store_true", help="leave the name guess out")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    folder = CHAIN_DIR / args.name
    if not folder.is_dir():
        logger.error("%s is not a data set", folder)
        return 2
    api_key = os.environ.get(KEY_VARIABLE)
    if not api_key:
        logger.warning("No %s in the environment: the search steps are skipped", KEY_VARIABLE)
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*"}
    with (
        httpx.Client(timeout=30) as search_client,
        httpx.Client(timeout=20, headers=headers) as client,
    ):
        searcher = make_searcher(search_client, api_key) if api_key else None
        run(
            folder,
            searcher,
            client,
            limit=args.limit,
            workers=args.workers,
            guess=not args.no_guess,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
