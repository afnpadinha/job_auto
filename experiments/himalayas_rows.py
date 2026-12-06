r"""Experiment: take remote jobs from Himalayas as rows the chain can read.

Another kind of job for `run_chain.py`: remote jobs from all over the world, from companies that
are not the ones Arbeitnow and the LinkedIn alerts bring. Rows are written to
`<out folder>/himalayas_rows.csv` in the columns the other experiments read (`linkedin_job_id`,
`title`, `company`, `city`); the id is `hi001`, `hi002`, ... There is no city on a remote job,
so `city` holds the places it is open to (`Remote` when it names none). Nothing goes to the
database. A posting counts as already seen when its title and company are in a rows file of
`--known` (a folder), ignoring case, accents and spacing.

Himalayas (`himalayas.app/jobs/api`, no key): 20 jobs a page, followed with the cursor the answer
gives, one second apart, at most 10 pages. Only the categories in `HIMALAYAS_CATEGORIES` are
kept, because the feed holds every kind of job. Terms read on 2026-12-06 (himalayas.app/terms#api):
personal use of the API is allowed with no key; 20 jobs a page; with a free key 60 requests a
minute; show a visible link back to Himalayas; do not pass the jobs to third parties; every Apply
action must use the API's `applicationLink`, never an employer or hiring-system link.

Only English jobs are kept, by the pipeline's own language gate (`english_gate.py`), unless
`--all-languages` is given. Needs no variables, but the image must hold `src/` (`--build`):
    docker compose run --build --rm --no-deps -v "$PWD/experiments:/app/experiments" worker \
        /app/.venv/bin/python experiments/himalayas_rows.py --out experiments/out/chain/remote
Run the tests with: uv run pytest experiments
"""

import argparse
import csv
import logging
import time
from pathlib import Path
from typing import Any

import httpx
from english_gate import is_english_posting
from fresh_arbeitnow_rows import key_of, write_rows
from verify_pages import HERE, USER_AGENT

logger = logging.getLogger("himalayas_rows")

HIMALAYAS_URL = "https://himalayas.app/jobs/api"
HIMALAYAS_PAGE = 20
HIMALAYAS_MAX_PAGES = 10
PAUSE_SECONDS = 1.0
DEFAULT_LIMIT = 100
HIMALAYAS_CATEGORIES = ("Developer", "Data Science")
ANYWHERE = "Remote"


def read_known(folder: Path | None) -> set[tuple[str, str]]:
    """The (title, company) pairs of every `*_rows.csv` in a folder, or none."""
    known: set[tuple[str, str]] = set()
    if folder is None or not folder.is_dir():
        return known
    for path in sorted(folder.glob("*_rows.csv")):
        with path.open(newline="", encoding="utf-8") as handle:
            known |= {key_of(row["title"], row["company"]) for row in csv.DictReader(handle)}
    return known


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _places(value: object) -> str:
    """The places a remote job is open to, as one line; `Remote` when it names none."""
    if isinstance(value, str):
        return value.strip() or ANYWHERE
    if isinstance(value, list):
        names = [_text(item) for item in value if _text(item)]
        return ", ".join(names) or ANYWHERE
    return ANYWHERE


def _row(
    prefix: str,
    rows: list[list[str]],
    seen: set[tuple[str, str]],
    title: str,
    company: str,
    city: str,
) -> None:
    """Add a row unless the job has no title or company or was seen before."""
    key = key_of(title, company)
    if not title or not company or key in seen:
        return
    seen.add(key)
    rows.append([f"{prefix}{len(rows) + 1:03d}", title, company, city])


def himalayas_rows(
    items: list[Any],
    known: set[tuple[str, str]],
    limit: int,
    categories: tuple[str, ...],
    *,
    english_only: bool = False,
) -> list[list[str]]:
    """The first `limit` Himalayas jobs in one of the categories, not seen before.

    With `english_only`, a job the pipeline's language gate would drop is left out too.
    """
    seen = set(known)
    rows: list[list[str]] = []
    for item in items:
        if len(rows) >= limit:
            break
        if not isinstance(item, dict):
            continue
        parents = item.get("parentCategories")
        if not isinstance(parents, list) or not set(parents) & set(categories):
            continue
        if english_only and not is_english_posting(item.get("title"), item.get("description")):
            continue
        place = _places(item.get("locationRestrictions"))
        _row("hi", rows, seen, _text(item.get("title")), _text(item.get("companyName")), place)
    return rows


def left_out_by_the_gate(items: list[Any], categories: tuple[str, ...]) -> int:
    """How many jobs in the wanted categories the pipeline's language gate would drop."""
    return sum(
        1
        for item in items
        if isinstance(item, dict)
        and isinstance(item.get("parentCategories"), list)
        and set(item["parentCategories"]) & set(categories)
        and not is_english_posting(item.get("title"), item.get("description"))
    )


def fetch_himalayas(
    client: httpx.Client, wanted: int, *, pause: float = PAUSE_SECONDS
) -> list[Any] | None:
    """Read up to `wanted` raw jobs, following the cursor. None if Himalayas did not answer."""
    items: list[Any] = []
    cursor: str | None = None
    for page in range(HIMALAYAS_MAX_PAGES):
        params: dict[str, Any] = {"limit": HIMALAYAS_PAGE}
        if cursor:
            params["cursor"] = cursor
        try:
            response = client.get(HIMALAYAS_URL, params=params)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            logger.error("Himalayas did not answer: %s", type(error).__name__)
            return None if not items else items
        jobs = payload.get("jobs") if isinstance(payload, dict) else None
        if not isinstance(jobs, list):
            logger.error("Himalayas answered with something that is not a list of jobs")
            return None if not items else items
        items += jobs
        cursor = payload.get("nextCursor")
        if len(items) >= wanted or not cursor or not jobs:
            break
        if page + 1 < HIMALAYAS_MAX_PAGES:
            time.sleep(pause)
    return items


def run(
    client: httpx.Client,
    out: Path,
    limit: int,
    *,
    known_folder: Path | None = None,
    overwrite: bool = False,
    himalayas_categories: tuple[str, ...] = HIMALAYAS_CATEGORIES,
    english_only: bool = True,
    pause: float = PAUSE_SECONDS,
) -> int:
    """Write the Himalayas rows. Returns the exit code.

    The rows file is kept if it exists, unless `overwrite`. 0 when written, 1 when Himalayas did
    not answer, 2 when the file exists and `overwrite` is off.
    """
    target = out / "himalayas_rows.csv"
    if target.exists() and not overwrite:
        logger.error("%s exists: use --overwrite to fetch again", target)
        return 2
    items = fetch_himalayas(client, limit * 3, pause=pause)
    if items is None:
        return 1
    rows = himalayas_rows(
        items, read_known(known_folder), limit, himalayas_categories, english_only=english_only
    )
    write_rows(target, rows)
    print(f"Himalayas: {len(items)} jobs read, {len(rows)} rows in {target}")
    if english_only:
        dropped = left_out_by_the_gate(items, himalayas_categories)
        print(f"Language gate: {dropped} jobs in the wanted categories are not English, left out.")
    return 0


def main() -> int:
    """Write the rows. Returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=HERE / "out" / "remote")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="how many rows")
    parser.add_argument("--known", type=Path, default=None, help="folder of rows files to skip")
    parser.add_argument("--overwrite", action="store_true", help="fetch again and replace")
    parser.add_argument(
        "--all-languages", action="store_true", help="do not apply the pipeline's language gate"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with httpx.Client(timeout=30, headers={"User-Agent": USER_AGENT}) as client:
        return run(
            client,
            args.out,
            args.limit,
            known_folder=args.known,
            overwrite=args.overwrite,
            english_only=not args.all_languages,
        )


if __name__ == "__main__":
    raise SystemExit(main())
