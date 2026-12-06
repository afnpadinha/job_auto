"""Experiment: find a company's hiring-system board from its name alone, and look for the job on it.

Hiring systems (Greenhouse, Ashby, Lever, Workable, Recruitee, Personio, JOIN, SmartRecruiters)
publish a company's jobs at an address made from one short name: `jobs.lever.co/<name>`. We
have no list of those names, so a company name is turned into a few likely ones
(`Trusted Shops SE (DE)` becomes `trustedshops`, `trusted-shops`, `trusted`) and each is tried on
each system; a wrong guess is a 404, one cheap request. The first board that lists jobs is
searched for the job with the same code as the careers step (`find_on_careers.search_company`:
match the title in the list, open the job's page, judge it), so a board that belongs to another
company with the same name is not accepted: its page has to name this company.

JOIN and SmartRecruiters have no public job list the crawler may use (SmartRecruiters' API
disallows crawlers in robots.txt), so their pages are read as pages, with robots.txt checked.
Workday is left out. A name with a dot (`roadsurfer.com`) cannot be a board name for the reader,
so it is not tried. Nothing goes to the database.
Run the tests with: uv run pytest experiments
"""

import re
import unicodedata
from typing import Any

from find_on_careers import (
    FIELDS,
    Fetcher,
    Job,
    Start,
    result_row,
    search_company,
)
from verify_pages import LEGAL_WORDS

NO_BOARD = "no board under the company's name"
GUESS_FIELDS = [*FIELDS, "guess", "tried"]
MAX_NAME_LENGTH = 40
MIN_FIRST_WORD = 5  # a shorter first word alone is too likely to be another company

# A name that ends like a web address (`mistral.ai`): the ending is kept as a variant.
ADDRESS_ENDINGS = frozenset("ai com io de co dev app net org tech eu uk".split())

# In the order tried for one name: the most widespread systems first.
STARTS = (
    ("greenhouse", "https://job-boards.greenhouse.io/{name}"),
    ("ashby", "https://jobs.ashbyhq.com/{name}"),
    ("lever", "https://jobs.lever.co/{name}"),
    ("workable", "https://apply.workable.com/{name}"),
    ("recruitee", "https://{name}.recruitee.com/"),
    ("personio", "https://{name}.jobs.personio.de/"),
    # No public list: their pages are read as pages (JOIN 5 jobs a page; a SmartRecruiters name
    # that does not exist is sent to its front page, which the crawl treats as no board).
    ("join", "https://join.com/companies/{name}"),
    ("smartrecruiters", "https://careers.smartrecruiters.com/{name}"),
)
# Legal forms only: "group" and "holding" can be part of a board's name (`the-exploration-company`).
LEGAL_FORMS = LEGAL_WORDS - {"group", "holding"}
_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")


def _words(company: str) -> tuple[list[str], str]:
    """The words of a company name (accents dropped, "(DE)" left out) and any address ending."""
    text = unicodedata.normalize("NFKD", company).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\([^)]*\)", " ", text)  # "(DE)" says where, not who
    words: list[str] = []
    ending = ""
    for raw in text.replace("&", " ").split():
        base, dot, suffix = raw.strip(".,").rpartition(".")
        if dot and base and suffix in ADDRESS_ENDINGS:
            raw, ending = base, suffix
        words += re.sub(r"[^a-z0-9]+", " ", raw).split()
    return words, ending


def board_names(company: str) -> list[str]:
    """The names a company might have on a hiring system, most likely first, without repeats.

    From the bare name (no legal form, "group", "holding" or leading "the": `trusted shops`),
    then from the name with those kept (`the-exploration-company` is a real board, and so can be
    `foo-group`), each joined and hyphenated; a name that ends like an address (`mistral.ai`)
    also gets the ending; last, a long first word alone.
    """
    words, ending = _words(company)
    brand = [word for word in words if word not in LEGAL_FORMS]
    core = [word for word in brand if word not in LEGAL_WORDS]
    while core and core[0] == "the":
        core.pop(0)
    names: list[str] = []
    for kept in (core, brand):
        if kept:
            names += ["".join(kept), "-".join(kept)]
            if ending:
                names += ["".join(kept) + ending, "-".join(kept) + "-" + ending]
    if len(core) > 1 and len(core[0]) >= MIN_FIRST_WORD:
        names.append(core[0])
    fits = [n for n in dict.fromkeys(names) if _NAME.fullmatch(n)]
    return [n for n in fits if 2 <= len(n) <= MAX_NAME_LENGTH]


def candidate_starts(company: str) -> list[tuple[str, str, Start]]:
    """Every (system, name, starting page) to try for a company, in the order to try them."""
    return [
        (vendor, name, Start(pattern.format(name=name), "name guess"))
        for name in board_names(company)
        for vendor, pattern in STARTS
    ]


def _lists_jobs(rows: list[dict[str, Any]]) -> bool:
    """Whether the board answered with a list of jobs (an empty or missing board does not count)."""
    return any(int(row["entries"] or 0) > 0 for row in rows)


def guess_company(
    fetcher: Fetcher, key: str, company: str, jobs: list[Job]
) -> list[dict[str, Any]]:
    """Look for a company's jobs on the first board found under its name. One row per job.

    Each guess has its own request cap (`key` plus system and name), so a few wrong guesses do
    not use up the requests the right board needs. Every row says which board was used
    (`guess`, `system:name`) and how many guesses it took (`tried`); with no board at all the
    rows say `NO_BOARD`.
    """
    tried = 0
    for vendor, name, start in candidate_starts(company):
        tried += 1
        rows = search_company(fetcher, f"guess:{key}:{vendor}:{name}", start, jobs)
        if _lists_jobs(rows):
            return [row | {"guess": f"{vendor}:{name}", "tried": tried} for row in rows]
    return [result_row(job, NO_BOARD, None, guess="", tried=tried) for job in jobs]
