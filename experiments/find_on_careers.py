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
import ipaddress
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse

import httpx
from search_careers import CAREER_WORDS, company_key, read_companies, read_verified, site_key
from verify_pages import (
    HERE,
    MAX_BYTES,
    PAUSE_SECONDS,
    USER_AGENT,
    PageFacts,
    Robots,
    SiteLimits,
    host_of,
    judge,
    norm,
    title_matches,
)
from verify_record import RECORD_NOTE, judge_record

from job_scout.apply_link.boards import (
    SMARTRECRUITERS_HOSTS,
    Entry,
    Listing,
    board_of,
    feed_url,
    parse_feed,
)

REQUEST_CAP = 6
MAX_DEPTH = 2  # the starting page, then the pages it leads to
MAX_REDIRECTS = 5
FEED_MAX_BYTES = 20_000_000  # a big company's whole job list is far larger than a page
MAX_LIST_LINKS = 3
MAX_JOIN_PAGES = 4  # JOIN shows 5 jobs a page: 4 pages are 20 jobs, 4 requests

# Outcomes of one job, in the order they are reported.
FOUND = "FOUND: right job, live"
NOT_VERIFIED = "match found, but its page did not verify"
NOT_LISTED = "not listed on the pages it could read"
UNREADABLE = "careers pages could not be read"
NO_START = "no careers page from the search"

_JOIN_PAGING = re.compile(r'"pagination":\s*\{"page":\s*(\d+),\s*"pageCount":\s*(\d+)')
_REDIRECTS = {301, 302, 303, 307, 308}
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


@dataclass
class Fetched:
    """The answer to one request. An empty `reason` means it worked."""

    text: str = ""
    final_url: str = ""
    reason: str = ""

    @property
    def ok(self) -> bool:
        """Whether the page or list came back."""
        return not self.reason


# ---- where a link points -------------------------------------------------------------------


def is_public(url: str) -> bool:
    """False for anything that is not an http(s) address on the open internet.

    The name is not looked up: a site whose name points at a private address is not caught.
    """
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


# ---- reading what a page or a job list shows -----------------------------------------------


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


# ---- asking for pages ----------------------------------------------------------------------


class Fetcher:
    """Makes the requests: public addresses only, polite, capped per company."""

    def __init__(
        self,
        client: httpx.Client,
        robots: Robots,
        pause: float = PAUSE_SECONDS,
        cap: int = REQUEST_CAP,
        sleep: Callable[[float], None] = time.sleep,
        limits: SiteLimits | None = None,
    ) -> None:
        """Start with no requests made. The client must not follow redirects by itself.

        `limits` can be shared with other steps, so a site that refused one is not asked by all.
        """
        self._client = client
        self._robots = robots
        self._pause = pause
        self._cap = cap
        self._sleep = sleep
        self.used: Counter[str] = Counter()
        self.limits = limits or SiteLimits()

    def get(self, company: str, url: str, *, feed: bool = False) -> Fetched:
        """Fetch a page, or a job list when `feed` is true (no robots.txt check for those).

        Counts every request against the company's cap, redirects included.
        """
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if not is_public(current):
                return Fetched(reason="address is not public")
            host = host_of(current)
            if self.limits.blocked(host):
                return Fetched(reason="rate limited (429)")  # more requests would only be refused
            if not feed:
                allowed = self._robots.allows(current)
                if allowed is None:
                    return Fetched(reason="robots.txt unreadable")
                if not allowed:
                    return Fetched(reason="robots.txt disallows")
            if self.used[company] >= self._cap:
                return Fetched(reason="request cap reached")
            self.used[company] += 1
            try:
                status, location, body = self._request(
                    current, FEED_MAX_BYTES if feed else MAX_BYTES
                )
            except httpx.HTTPError as error:
                return Fetched(reason=f"error: {type(error).__name__}")
            finally:
                self._sleep(self._pause)
            if status in _REDIRECTS and location:
                current = urljoin(current, location)
                continue
            if status == 429:
                self.limits.record(host)
                return Fetched(reason="rate limited (429)")
            if status != 200:
                return Fetched(reason=f"HTTP {status}")
            return Fetched(body.decode("utf-8", errors="replace"), current)
        return Fetched(reason="too many redirects")

    def _request(self, url: str, limit: int) -> tuple[int, str, bytes]:
        with self._client.stream("GET", url) as response:
            body = b""
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > limit:
                    break
            return response.status_code, response.headers.get("location", ""), body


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


# ---- which jobs, which companies -----------------------------------------------------------


def pick_start(results: list[dict[str, str]]) -> Start | None:
    """The page to begin on, from one company's search results (in rank order).

    A hiring-system board is better than the company's own careers page, which is better than
    its site. Anything else (aggregators, other companies) is not used.
    """
    for kind in ("board", "own careers page", "own site"):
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
        fetcher = Fetcher(client, Robots(client))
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
