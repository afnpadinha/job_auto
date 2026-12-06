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
counted), one second between requests, two answers of 429 stop the run. HTML pages are opened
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
import json
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse
from xml.etree import ElementTree

import httpx
from search_careers import CAREER_WORDS, company_key, read_companies, read_verified, site_key
from verify_pages import (
    HERE,
    MAX_BYTES,
    PAUSE_SECONDS,
    USER_AGENT,
    PageFacts,
    Robots,
    judge,
    norm,
    title_matches,
)

REQUEST_CAP = 6
MAX_DEPTH = 2  # the starting page, then the pages it leads to
MAX_REDIRECTS = 5
FEED_MAX_BYTES = 20_000_000  # a big company's whole job list is far larger than a page
MAX_LIST_LINKS = 3
SMARTRECRUITERS_PAGE = 100

# Outcomes of one job, in the order they are reported.
FOUND = "FOUND: right job, live"
NOT_VERIFIED = "match found, but its page did not verify"
NOT_LISTED = "not listed on the pages it could read"
UNREADABLE = "careers pages could not be read"
NO_START = "no careers page from the search"

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_GREENHOUSE_HOSTS = {"boards.greenhouse.io", "job-boards.greenhouse.io"}
_PERSONIO_SUFFIXES = ("jobs.personio.de", "jobs.personio.com")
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


@dataclass(frozen=True)
class Entry:
    """One job as a careers page lists it: its title, where, and its link."""

    title: str
    location: str
    url: str


@dataclass(frozen=True)
class Board:
    """A company's list of jobs on a hiring system."""

    vendor: str
    name: str
    host: str


@dataclass(frozen=True)
class Start:
    """The page a company's search begins on, and what the search called it."""

    url: str
    kind: str


@dataclass
class Listing:
    """What one page showed: the jobs on it, the pages worth reading next, and a remark."""

    entries: list[Entry]
    follow: list[str] = field(default_factory=list)
    note: str = ""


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


def board_of(url: str) -> Board | None:
    """The company list on a hiring system that a link belongs to, or None.

    The name is checked against a plain pattern, since it goes into a request address.
    """
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    segments = [part for part in parts.path.split("/") if part]
    first = segments[0] if segments else ""
    labels = host.split(".")
    vendor, name = "", ""
    if host in _GREENHOUSE_HOSTS:
        vendor, name = "greenhouse", first
    elif host == "jobs.lever.co":
        vendor, name = "lever", first
    elif host.endswith(".ashbyhq.com") and labels[0] not in ("www", "api"):
        vendor, name = "ashby", first
    elif host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com"):
        vendor, name = "smartrecruiters", first
    elif host == "apply.workable.com":
        vendor, name = "workable", first
    elif host.endswith(".recruitee.com") and len(labels) == 3 and labels[0] != "www":
        vendor, name = "recruitee", labels[0]
    elif len(labels) == 4 and ".".join(labels[1:]) in _PERSONIO_SUFFIXES:
        vendor, name = "personio", labels[0]
    elif host == "join.com" and first == "companies" and len(segments) == 2:
        vendor, name = "join", segments[1]
    if not vendor or not _NAME.fullmatch(name):
        return None
    return Board(vendor, name, host)


def feed_url(board: Board) -> str | None:
    """Where the hiring system publishes the company's jobs, or None if it does not."""
    name = board.name
    feeds = {
        "recruitee": f"https://{name}.recruitee.com/api/offers/",
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{name}/jobs",
        "lever": f"https://api.lever.co/v0/postings/{name}?mode=json",
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{name}",
        "smartrecruiters": (
            f"https://api.smartrecruiters.com/v1/companies/{name}/postings"
            f"?limit={SMARTRECRUITERS_PAGE}"
        ),
        "workable": f"https://apply.workable.com/api/v1/widget/accounts/{name}",
        "personio": f"https://{name}.{board.host.split('.', 1)[-1]}/xml",
    }
    return feeds.get(board.vendor)


# ---- reading what a page or a job list shows -----------------------------------------------


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _items(payload: Any, key: str | None) -> list[Any]:
    items = payload.get(key) if key and isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ValueError(f"the answer has no list of jobs{f' under {key!r}' if key else ''}")
    return items


def _inner(value: Any, key: str) -> str:
    return _text(value.get(key)) if isinstance(value, dict) else ""


def _feed_entries(board: Board, payload: Any) -> tuple[list[Entry], str]:
    """The entries of a JSON job list, and a remark if the list is cut short."""
    note = ""
    jobs: list[dict[str, Any]]
    if board.vendor == "recruitee":
        jobs = [j for j in _items(payload, "offers") if isinstance(j, dict)]
        rows = [
            (j.get("title"), j.get("city") or j.get("location"), j.get("careers_url")) for j in jobs
        ]
    elif board.vendor == "greenhouse":
        jobs = [j for j in _items(payload, "jobs") if isinstance(j, dict)]
        rows = [
            (j.get("title"), _inner(j.get("location"), "name"), j.get("absolute_url")) for j in jobs
        ]
    elif board.vendor == "lever":
        jobs = [j for j in _items(payload, None) if isinstance(j, dict)]
        rows = [
            (j.get("text"), _inner(j.get("categories"), "location"), j.get("hostedUrl"))
            for j in jobs
        ]
    elif board.vendor == "ashby":
        jobs = [j for j in _items(payload, "jobs") if isinstance(j, dict)]
        rows = [(j.get("title"), j.get("location"), j.get("jobUrl")) for j in jobs]
    elif board.vendor == "workable":
        jobs = [j for j in _items(payload, "jobs") if isinstance(j, dict)]
        rows = [(j.get("title"), j.get("city"), j.get("url")) for j in jobs]
    else:  # smartrecruiters
        jobs = [j for j in _items(payload, "content") if isinstance(j, dict)]
        rows = [
            (
                j.get("name"),
                _inner(j.get("location"), "city"),
                f"https://jobs.smartrecruiters.com/{board.name}/{j['id']}" if j.get("id") else "",
            )
            for j in jobs
        ]
        total = payload.get("totalFound") if isinstance(payload, dict) else None
        if isinstance(total, int) and total > len(jobs):
            note = f"only the first {len(jobs)} of {total} jobs"
    entries = [Entry(_text(t), _text(loc), _text(u)) for t, loc, u in rows]
    return [entry for entry in entries if entry.title and entry.url], note


def _personio_entries(board: Board, text: str) -> list[Entry]:
    root = ElementTree.fromstring(text)
    if root.tag != "workzag-jobs":
        raise ValueError("the answer is not a Personio job list")
    base = f"https://{board.name}.{board.host.split('.', 1)[-1]}/job/"
    entries = []
    for position in root.findall("position"):
        title = _text(position.findtext("name"))
        job_id = _text(position.findtext("id"))
        if title and job_id:
            entries.append(Entry(title, _text(position.findtext("office")), base + job_id))
    return entries


def parse_feed(board: Board, text: str) -> Listing:
    """Read the answer of a hiring system's public job list.

    Raises:
        ValueError: If the answer is not in the shape that system is known to use.
    """
    if board.vendor == "personio":
        try:
            return Listing(_personio_entries(board, text))
        except ElementTree.ParseError as error:
            raise ValueError(f"the answer is not XML ({error})") from error
    entries, note = _feed_entries(board, json.loads(text))
    return Listing(entries, note=note)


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
    note = "" if entries else "the page has no links (probably JavaScript)"
    return Listing(entries, boards[:1] + lists[:MAX_LIST_LINKS], note)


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
    ) -> None:
        """Start with no requests made. The client must not follow redirects by itself."""
        self._client = client
        self._robots = robots
        self._pause = pause
        self._cap = cap
        self._sleep = sleep
        self.used: Counter[str] = Counter()
        self.limited = 0

    @property
    def stopped(self) -> bool:
        """True after two answers of 429: more requests would only be refused."""
        return self.limited >= 2

    def get(self, company: str, url: str, *, feed: bool = False) -> Fetched:
        """Fetch a page, or a job list when `feed` is true (no robots.txt check for those).

        Counts every request against the company's cap, redirects included.
        """
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if not is_public(current):
                return Fetched(reason="address is not public")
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
                self.limited += 1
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
        if board:
            if (board.vendor, board.name) in self._boards:
                return
            self._boards.add((board.vendor, board.name))
        feed = feed_url(board) if board else None
        got = self._fetcher.get(self._company, feed or url, feed=feed is not None)
        if not got.ok:
            self.notes.append(f"{feed or url}: {got.reason}")
            return
        try:
            if board and feed:
                listing = parse_feed(board, got.text)
                self.route.append(f"{board.vendor} feed")
            else:
                listing = html_listing(url, got.text, self._boards)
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


def _row(job: Job, outcome: str, start: Start | None, **more: Any) -> dict[str, Any]:
    base = {
        "id": job.id,
        "origin": job.origin,
        "company": job.company,
        "start_kind": start.kind if start else "",
        "start_url": start.url if start else "",
        "outcome": outcome,
    }
    return {name: "" for name in FIELDS} | base | more


def _open_match(
    fetcher: Fetcher, name: str, job: Job, start: Start, entry: Entry, crawl: Crawl
) -> dict:
    """Open the entry found, judge its page, and make the job's row."""
    shared = {
        "route": " > ".join(crawl.route),
        "entries": len(crawl.entries),
        "found_url": entry.url,
    }
    got = fetcher.get(name, entry.url)
    if not got.ok:
        return _row(job, NOT_VERIFIED, start, page_verdict=got.reason, **shared)
    facts = judge(
        {"title": job.title, "company": job.company, "city": job.city}, got.text, got.final_url
    )
    outcome = FOUND if facts["verdict"].startswith("VERIFIED") else NOT_VERIFIED
    return _row(
        job, outcome, start, page_verdict=facts["verdict"], city_ok=facts["city_ok"],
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
        return [_row(job, NO_START, None) for job in jobs]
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
            _row(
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
        origin = "arbeitnow" if "arbeitnow" in path.name else "linkedin"
        with path.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                job_id = row["linkedin_job_id"]
                if (origin, job_id) not in verified:
                    jobs.append(Job(job_id, origin, row["title"], row["company"], row["city"]))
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
            if fetcher.stopped:
                print("two answers of 429: stopping")
                break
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
