"""Look for a job on its company's careers pages, and judge the page it points to.

The crawl starts on one page (a hiring-system board, or the company's own careers page) and
widens a level at a time: a known hiring system is read through its public job list, any other
page through its links. The job is looked for by title among the entries found (the city picks
between two), the entry's page is opened and judged by `judge`, and a page that cannot be judged
gets a second chance from the hiring system's record of the job. Every request goes through the
polite `Fetcher`, so the caps, pauses and robots.txt apply. No database, no search service.
"""

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

from job_scout.apply_link.boards import (
    SMARTRECRUITERS_HOSTS,
    Entry,
    Listing,
    board_of,
    feed_url,
    parse_feed,
)
from job_scout.apply_link.judge import (
    RECORD_NOTE,
    PageFacts,
    judge,
    judge_record,
    norm,
    title_matches,
)
from job_scout.apply_link.links import CAREER_WORDS, site_key
from job_scout.apply_link.web import Fetcher

MAX_DEPTH = 2  # the starting page, then the pages it leads to
MAX_LIST_LINKS = 3
MAX_JOIN_PAGES = 4  # JOIN shows 5 jobs a page: 4 pages are 20 jobs, 4 requests

# Outcomes of one job, in the order they are reported.
FOUND = "FOUND: right job, live"
NOT_VERIFIED = "match found, but its page did not verify"
NOT_LISTED = "not listed on the pages it could read"
UNREADABLE = "careers pages could not be read"
NO_START = "no careers page from the search"

_JOIN_PAGING = re.compile(r'"pagination":\s*\{"page":\s*(\d+),\s*"pageCount":\s*(\d+)')
FIELDS = [
    "id", "origin", "company", "start_kind", "start_url", "route", "entries", "title_hits",
    "found_url", "outcome", "page_verdict", "city_ok", "apply", "apply_methods", "jsonld", "note",
]  # fmt: skip


@dataclass(frozen=True)
class Job:
    """One job we want to find again."""

    id: str
    origin: str
    title: str
    company: str
    city: str
    board_url: str = ""  # the posting's address on the board it came from, when the rows keep it


@dataclass(frozen=True)
class Start:
    """The page a company's search begins on, and what the search called it."""

    url: str
    kind: str


def _absolute(base: str, href: str) -> str | None:
    href = href.strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
        return None
    url = urldefrag(urljoin(base, href))[0]
    return url if urlparse(url).scheme in ("http", "https") else None


def html_listing(page_url: str, html: str, known_boards: set[tuple[str, str]]) -> Listing:
    """Read an ordinary page: every link is an entry, and some are worth following.

    Args:
        page_url: Where the page was served from.
        html: The page.
        known_boards: (vendor, name) pairs already read, which are not followed again.

    Returns:
        The links as entries, then up to one new hiring-system board and up to
        `MAX_LIST_LINKS` pages of the same site that look like job lists.
    """
    page = PageFacts()
    page.feed(html)
    entries: list[Entry] = []
    seen: set[str] = set()
    for href, label in page.links:
        target = _absolute(page_url, href)
        if target and label and target not in seen:
            seen.add(target)
            entries.append(Entry(label, "", target))
    boards: list[str] = []
    seen_boards = set(known_boards)
    lists: list[str] = []
    this_site = site_key(page_url)
    for entry in entries:
        board = board_of(entry.url)
        if board:
            if (board.vendor, board.name) not in seen_boards:
                seen_boards.add((board.vendor, board.name))
                boards.append(entry.url)
        elif (
            this_site
            and site_key(entry.url) == this_site
            and entry.url != page_url
            and CAREER_WORDS.search(urlparse(entry.url).path + " " + entry.title)
        ):
            lists.append(entry.url)
    more_pages, cut = _join_pages(page_url, html)
    note = "" if entries else "the page has no links (probably JavaScript)"
    follow = boards[:1] + lists[:MAX_LIST_LINKS] + more_pages
    return Listing(entries, follow, "; ".join(part for part in (note, cut) if part))


def _join_pages(page_url: str, html: str) -> tuple[list[str], str]:
    """The other pages of a JOIN company's job list (`?page=2`, ...), and a remark if cut short.

    JOIN shows 5 jobs a page and says in the first page how many pages there are. Only the
    first page leads on to the others, so a page is never followed to itself.
    """
    board = board_of(page_url)
    paging = _JOIN_PAGING.search(html)
    if not board or board.vendor != "join" or not paging or int(paging[1]) != 1:
        return [], ""
    count = int(paging[2])
    base = page_url.split("?", 1)[0]
    pages = [f"{base}?page={number}" for number in range(2, min(count, MAX_JOIN_PAGES) + 1)]
    cut = f"JOIN board has {count} pages, only the first {MAX_JOIN_PAGES} were read"
    return pages, cut if count > MAX_JOIN_PAGES else ""


def _is_vendor_front_page(url: str) -> bool:
    """Whether an address is SmartRecruiters' own front page, where a made-up company is sent."""
    parts = urlparse(url)
    return (parts.hostname or "") in SMARTRECRUITERS_HOSTS and not parts.path.strip("/")


def pick(job: Job, entries: list[Entry]) -> tuple[Entry | None, int]:
    """The entry that looks like the job, and how many entries looked like it.

    An entry whose place names the job's city is preferred over one that does not.
    """
    hits = [entry for entry in entries if title_matches(job.title, [entry.title])]
    if not hits:
        return None, 0
    city = norm(job.city)
    in_city = [entry for entry in hits if city and city in norm(entry.location)]
    return (in_city or hits)[0], len(hits)


# ---- one company ---------------------------------------------------------------------------


class Crawl:
    """What can be seen of one company's careers pages, widened one level at a time."""

    def __init__(self, fetcher: Fetcher, company: str, start: Start) -> None:
        """Begin with the starting page waiting to be read."""
        self._fetcher = fetcher
        self._company = company
        self._frontier = [start.url]
        self._seen_urls = {start.url}
        self._boards: set[tuple[str, str]] = set()
        self._depth = 0
        self.entries: list[Entry] = []
        self.notes: list[str] = []
        self.route: list[str] = []

    def widen(self) -> bool:
        """Read the pages waiting. False if there is nothing left to read or the depth is spent."""
        if not self._frontier or self._depth >= MAX_DEPTH:
            return False
        pages, self._frontier = self._frontier, []
        for url in pages:
            self._read(url)
        self._depth += 1
        return True

    def _read(self, url: str) -> None:
        board = board_of(url)
        feed = feed_url(board) if board else None
        if board:
            # A list is read once; a board shown as pages (JOIN) is read page by page.
            if feed and (board.vendor, board.name) in self._boards:
                return
            self._boards.add((board.vendor, board.name))
        got = self._fetcher.get(self._company, feed or url, feed=feed is not None)
        if not got.ok:
            self.notes.append(f"{feed or url}: {got.reason}")
            return
        if board and not feed and _is_vendor_front_page(got.final_url):
            self.notes.append(f"{url}: no such board (sent to the front page)")
            return
        try:
            if board and feed:
                listing = parse_feed(board, got.text)
                self.route.append(f"{board.vendor} feed")
            else:
                # links are relative to where the page ended up, not to the address first asked
                listing = html_listing(got.final_url or url, got.text, self._boards)
                self.route.append("page links")
        except ValueError as error:
            self.notes.append(f"{feed}: {error}")
            return
        self.entries += listing.entries
        if listing.note:
            self.notes.append(listing.note)
        for target in listing.follow:
            if target not in self._seen_urls:
                self._seen_urls.add(target)
                self._frontier.append(target)


def result_row(job: Job, outcome: str, start: Start | None, **more: Any) -> dict[str, Any]:
    """One row of the results table: every column present, empty unless given."""
    base = {
        "id": job.id,
        "origin": job.origin,
        "company": job.company,
        "start_kind": start.kind if start else "",
        "start_url": start.url if start else "",
        "outcome": outcome,
    }
    return {name: "" for name in FIELDS} | base | more


def _judge_by_record(fetcher: Fetcher, name: str, job: Job, entry: Entry) -> dict | None:
    """Judge the job from the hiring system's record of it; None when it has none or says no.

    Used when the job's own page could not be judged. The record is asked like a page: its site's
    robots.txt must allow it, and it counts against the company's cap.
    """
    if not entry.record:
        return None
    got = fetcher.get(name, entry.record)
    if not got.ok:
        return None
    facts = judge_record(
        entry.vendor, got.text, {"title": job.title, "company": job.company, "city": job.city}
    )
    return facts if facts["verdict"].startswith("VERIFIED") else None


def _open_match(
    fetcher: Fetcher, name: str, job: Job, start: Start, entry: Entry, crawl: Crawl
) -> dict:
    """Open the entry found, judge its page, and make the job's row.

    A page that cannot be judged (it did not open, was drawn by JavaScript, or does not name
    the company) gets a second chance from the job's record, when the hiring system has one.
    """
    shared = {
        "route": " > ".join(crawl.route),
        "entries": len(crawl.entries),
        "found_url": entry.url,
    }
    got = fetcher.get(name, entry.url)
    facts = (
        judge(
            {"title": job.title, "company": job.company, "city": job.city},
            got.text,
            got.final_url,
        )
        if got.ok
        else None
    )
    verdict = facts["verdict"] if facts else got.reason
    if not verdict.startswith("VERIFIED") and (
        recorded := _judge_by_record(fetcher, name, job, entry)
    ):
        return result_row(
            job, FOUND, start, page_verdict=recorded["verdict"], city_ok=recorded["city_ok"],
            note=f"{RECORD_NOTE} (page: {verdict})", **shared,
        )  # fmt: skip
    if facts is None:
        return result_row(job, NOT_VERIFIED, start, page_verdict=got.reason, **shared)
    outcome = FOUND if verdict.startswith("VERIFIED") else NOT_VERIFIED
    return result_row(
        job, outcome, start, page_verdict=verdict, city_ok=facts["city_ok"],
        apply=facts["apply"], apply_methods=facts["apply_methods"], jsonld=facts["jsonld"],
        **shared,
    )  # fmt: skip


def search_company(
    fetcher: Fetcher, name: str, start: Start | None, jobs: list[Job]
) -> list[dict[str, Any]]:
    """Look for each of a company's jobs on its careers pages. One row per job.

    Reads the starting page, then looks for every job; the jobs still missing widen the search
    by one more level of pages, until all are found or there is nothing more to read.
    """
    if start is None:
        return [result_row(job, NO_START, None) for job in jobs]
    crawl = Crawl(fetcher, name, start)
    rows: list[dict[str, Any]] = []
    pending = list(jobs)
    crawl.widen()
    while pending:
        still_missing = []
        for job in pending:
            entry, count = pick(job, crawl.entries)
            if entry is None:
                still_missing.append(job)
                continue
            rows.append(
                _open_match(fetcher, name, job, start, entry, crawl) | {"title_hits": count}
            )
        pending = still_missing
        if not pending or not crawl.widen():
            break
    for job in pending:
        outcome = NOT_LISTED if crawl.entries else UNREADABLE
        rows.append(
            result_row(
                job,
                outcome,
                start,
                route=" > ".join(crawl.route),
                entries=len(crawl.entries),
                title_hits=0,
                note="; ".join(crawl.notes),
            )  # fmt: skip
        )
    return rows
