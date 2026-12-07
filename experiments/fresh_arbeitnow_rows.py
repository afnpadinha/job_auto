r"""Experiment: take new Arbeitnow postings as the rows the other experiments read.

One request to the Arbeitnow API (the newest 300 postings, the same call the pipeline makes),
then the first `--limit` postings that are not already in the rows file of the last run
(`--known`, by default the file being written), written
in the columns `search_alerts.py` and the later steps read (`linkedin_job_id`, `title`,
`company`, `city`; the id is `an001`, `an002`, ...), plus `board_url`, the posting's address on
Arbeitnow, which the board hop reads. A posting counts as already seen when its title and
company are the same, ignoring case, accents and spacing. Nothing goes to the database.
The file is not overwritten unless `--overwrite` is given: copy the old results first.
Only English postings are taken, by the pipeline's own language gate (`english_gate.py`), unless
`--all-languages` is given.

Needs no variables. The image needs a rebuild (`--build`) when `src/` changed:
    docker compose run --build --rm --no-deps -v "$PWD/experiments:/app/experiments" worker \
        /app/.venv/bin/python experiments/fresh_arbeitnow_rows.py
Run the tests with: uv run pytest experiments
"""

import argparse
import csv
import logging
from pathlib import Path
from typing import Any

import httpx
from english_gate import is_english_posting
from verify_pages import HERE, USER_AGENT

from job_scout.apply_link.judge import norm
from job_scout.sources.arbeitnow import fetch_page
from job_scout.sources.errors import FetchError

logger = logging.getLogger("fresh_arbeitnow_rows")

API_URL = "https://www.arbeitnow.com/api/job-board-api"  # the `base_url` of sources.yaml
DEFAULT_LIMIT = 100
# `board_url` is the posting's own address on the board; other sources leave it empty.
FIELDS = ["linkedin_job_id", "title", "company", "city", "board_url"]


def key_of(title: str, company: str) -> tuple[str, str]:
    """What makes two postings the same for this purpose: title and company, normalised."""
    return norm(title), norm(company)


def read_known(path: Path) -> set[tuple[str, str]]:
    """The (title, company) pairs of a rows file, or none if the file does not exist."""
    if not path.exists():
        return set()
    with path.open(newline="", encoding="utf-8") as handle:
        return {key_of(row["title"], row["company"]) for row in csv.DictReader(handle)}


def fresh_rows(
    items: list[Any], known: set[tuple[str, str]], limit: int, *, english_only: bool = False
) -> list[list[str]]:
    """The first `limit` postings not seen before, as `[id, title, company, city, board_url]` rows.

    Postings without a title or a company, things that are not postings, and repeats inside the
    list itself are skipped. With `english_only`, so are the postings the pipeline's language
    gate would drop.
    """
    seen = set(known)
    rows: list[list[str]] = []
    for item in items:
        if len(rows) >= limit:
            break
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        company = str(item.get("company_name") or "").strip()
        key = key_of(title, company)
        if not title or not company or key in seen:
            continue
        if english_only and not is_english_posting(title, item.get("description")):
            continue
        seen.add(key)
        city = str(item.get("location") or "").strip()
        board_url = str(item.get("url") or "").strip()
        rows.append([f"an{len(rows) + 1:03d}", title, company, city, board_url])
    return rows


def write_rows(path: Path, rows: list[list[str]]) -> None:
    """Write the rows with a header line."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(FIELDS)
        # a source without a board address (Himalayas, alerts) gives shorter rows: pad them
        writer.writerows([*row, *[""] * (len(FIELDS) - len(row))] for row in rows)


def run(
    client: httpx.Client,
    out: Path,
    limit: int,
    *,
    overwrite: bool,
    known_file: Path | None = None,
    english_only: bool = True,
) -> int:
    """Fetch the newest postings and write the fresh ones. Returns the exit code.

    The postings already in `known_file` (by default the file being written) are not taken, and
    with `english_only` neither are the ones the pipeline's language gate would drop.
    """
    if out.exists() and not overwrite:
        logger.error("%s exists: copy the old run's files first, then use --overwrite", out)
        return 2
    known = read_known(known_file or out)
    try:
        payload = fetch_page(client, API_URL)
    except FetchError as error:
        logger.error("Arbeitnow did not answer: %s (%s)", error.reason, error.error_type)
        return 1
    items = payload["data"]
    unseen = fresh_rows(items, known, len(items))
    rows = fresh_rows(items, known, limit, english_only=english_only)
    write_rows(out, rows)
    print(
        f"{len(items)} postings on the page, {len(known)} rows of the last run, "
        f"{len(rows)} new rows written to {out}"
    )
    if english_only:
        # Counted on every unseen posting, not only the ones that were taken.
        english = fresh_rows(items, known, len(items), english_only=True)
        print(f"Language gate: {len(unseen) - len(english)} unseen postings are not English.")
    return 0


def main() -> int:
    """Write the new rows. Returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=HERE / "arbeitnow_rows.csv")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="how many new rows")
    parser.add_argument("--overwrite", action="store_true", help="replace the rows file")
    parser.add_argument(
        "--known", type=Path, default=None, help="rows file whose postings are not taken again"
    )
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
            overwrite=args.overwrite,
            known_file=args.known,
            english_only=not args.all_languages,
        )


if __name__ == "__main__":
    raise SystemExit(main())
