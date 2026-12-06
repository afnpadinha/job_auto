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
import json
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from difflib import SequenceMatcher
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib import robotparser
from urllib.parse import urlparse

import httpx

HERE = Path(__file__).parent
USER_AGENT = "job-scout-experiment/0.1 (personal project; one page per job)"
ROBOTS_TOKEN = "job-scout-experiment"
MAX_BYTES = 1_500_000
PAUSE_SECONDS = 1.0
TITLE_SIMILARITY = 0.85

# Words that are part of a company's legal form, not its name.
LEGAL_WORDS = {
    "gmbh", "ag", "se", "ug", "kg", "ltd", "limited", "inc", "llc", "bv", "nv", "sa", "sas",
    "sarl", "srl", "spa", "oy", "ab", "as", "aps", "co", "corp", "corporation", "plc", "mbh",
    "gbr", "ohg", "kgaa", "holding", "group", "e", "v",
}  # fmt: skip

MAX_429_PER_SITE = 2  # answers of 429 from one site, then it is not asked again


def host_of(url: str) -> str:
    """The host of an address, or an empty text if it has none."""
    return urlparse(url).hostname or ""


class SiteLimits:
    """How often each site answered 429, and so which sites are not to be asked again."""

    def __init__(self, maximum: int = MAX_429_PER_SITE) -> None:
        """Start with no answers counted."""
        self._maximum = maximum
        self._answers: Counter[str] = Counter()

    def record(self, host: str) -> None:
        """Count one more 429 from this site."""
        self._answers[host] += 1

    def blocked(self, host: str) -> bool:
        """True once the site has answered 429 as often as allowed: more requests are refused."""
        return self._answers[host] >= self._maximum


# Phrases a page shows when the vacancy is gone.
CLOSED_PHRASES = [
    "no longer available", "no longer accepting", "position has been filled", "job is closed",
    "not accepting applications", "this job has expired", "job has expired",
    "vacancy has been filled", "nicht mehr verfügbar", "stelle ist besetzt",
    "stelle wurde besetzt", "diese stelle ist nicht mehr", "page not found", "job not found",
    "posting is closed", "role has been filled",
]  # fmt: skip

_VENDOR_HOSTS = (
    ("recruitee.com", "recruitee"), ("ashbyhq.com", "ashby"), ("greenhouse.io", "greenhouse"),
    ("lever.co", "lever"), ("smartrecruiters.com", "smartrecruiters"), ("personio", "personio"),
    ("workable.com", "workable"), ("teamtailor.com", "teamtailor"), ("bamboohr.com", "bamboohr"),
)  # fmt: skip
_APPLY_LABEL = re.compile(r"(?i)\bapply\b|bewerb")
_APPLY_HREF = re.compile(r"(?i)/apply|/c/new|application")
# Words in an email address or its link text that say it is where applications go.
_APPLY_MAIL = re.compile(
    r"(?i)bewerb|apply|application|\bjobs?\b|karriere|career|recruit|\bhr\b|personal|talent|stellen"
)
_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_APPLY_NEAR = re.compile(r"(?i)bewerb|apply|application")
_ADDRESS_CONTEXT_BEFORE = 120  # characters of text before an address that may say "apply to"
_ADDRESS_CONTEXT_AFTER = 40


def vendor_of(url: str) -> str:
    """Name the hiring system a page is on, or 'own domain'."""
    host = (urlparse(url).hostname or "").lower()
    if host == "join.com" or host.endswith(".join.com"):
        return "join"
    for part, name in _VENDOR_HOSTS:
        if part in host:
            return name
    return "own domain"


def norm(text: str) -> str:
    """Lowercase letters and digits only, accents dropped, single spaces."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", ascii_text).split())


def without_tags(title: str) -> str:
    """Drop "(m/f/d)" and "[w/m/x]" style tags from a job title."""
    return re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title)


class PageFacts(HTMLParser):
    """Collects what the checks need from one HTML page: title, headings, links, JSON-LD."""

    def __init__(self) -> None:
        """Start empty."""
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.headings: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.json_ld: list[str] = []
        self.meta: dict[str, str] = {}
        self.forms = 0
        self.file_inputs = 0
        self._open: list[str] = []
        self._buffer = ""
        self._href: str | None = None
        self._in_json_ld = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Note the start of a tag the checks care about."""
        attributes = {key: value or "" for key, value in attrs}
        if tag == "script" and attributes.get("type", "").lower() == "application/ld+json":
            self._in_json_ld, self._buffer = True, ""
        elif tag in ("title", "h1", "a"):
            self._open.append(tag)
            self._buffer = ""
            if tag == "a":
                self._href = attributes.get("href")
        elif tag == "meta":
            key = attributes.get("property") or attributes.get("name")
            if key and attributes.get("content"):
                self.meta[key.lower()] = attributes["content"]
        elif tag == "form":
            self.forms += 1
        elif tag == "input" and attributes.get("type", "").lower() == "file":
            self.file_inputs += 1

    def handle_endtag(self, tag: str) -> None:
        """Close the title, heading, link or JSON-LD block that was open."""
        if tag == "script" and self._in_json_ld:
            self.json_ld.append(self._buffer)
            self._in_json_ld = False
        elif tag in self._open:
            self._open.remove(tag)
            text = " ".join(self._buffer.split())
            if tag == "title":
                self.title = text
            elif tag == "h1":
                self.headings.append(text)
            elif self._href:
                self.links.append((self._href, text))
            if tag == "a":
                self._href = None

    def handle_data(self, data: str) -> None:
        """Keep the text of the tag that is open."""
        if self._in_json_ld or self._open:
            self._buffer += data


def visible_text(html: str) -> str:
    """The text of a page without scripts, styles and tags."""
    html = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html)
    return " ".join(re.sub(r"(?s)<[^>]+>", " ", html).split())


def job_postings(blocks: list[str]) -> list[dict[str, Any]]:
    """Every `JobPosting` object inside the JSON-LD blocks of a page, however nested."""
    found: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            kind = node.get("@type")
            if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                found.append(node)
            for value in node.values():
                if isinstance(value, list | dict):
                    walk(value)

    for block in blocks:
        try:
            walk(json.loads(block))
        except ValueError:
            continue
    return found


def company_named(company: str, text: str) -> bool:
    """Whether a company's name, without its legal form, is in a text already run through `norm`."""
    words = norm(company).split()
    core = " ".join(word for word in words if word not in LEGAL_WORDS) or " ".join(words)
    return bool(core) and (core in text or core.replace(" ", "") in text.replace(" ", ""))


def title_matches(wanted: str, seen: list[str]) -> bool:
    """Whether any of the texts is the wanted job title (tags, case and accents ignored)."""
    target = norm(without_tags(wanted))
    if not target:
        return False
    for text in seen:
        candidate = norm(without_tags(text))
        if not candidate:
            continue
        if (
            candidate == target
            or target in candidate
            or SequenceMatcher(None, candidate, target).ratio() >= TITLE_SIMILARITY
        ):
            return True
    return False


def _is_expired(posting: dict[str, Any], now: datetime) -> bool:
    valid_through = posting.get("validThrough")
    if not isinstance(valid_through, str):
        return False
    try:
        moment = datetime.fromisoformat(valid_through.replace("Z", "+00:00"))
    except ValueError:
        return False
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)) < now


def _email_apply(page: PageFacts, text: str) -> bool:
    """Whether the page gives an email address to apply to.

    Either a `mailto:` link whose address or text looks like an application address
    (`bewerbung@`, `jobs@`, `hr@`), or an address in the text close to the word "apply" or
    "Bewerbung". A plain contact address (`info@`) does not count.
    """
    for href, label in page.links:
        if href.lower().startswith("mailto:") and _APPLY_MAIL.search(href[7:] + " " + label):
            return True
    for found in _ADDRESS.finditer(text):
        before = text[max(0, found.start() - _ADDRESS_CONTEXT_BEFORE) : found.start()]
        after = text[found.end() : found.end() + _ADDRESS_CONTEXT_AFTER]
        if _APPLY_NEAR.search(before + " " + after):
            return True
    return False


def apply_methods(page: PageFacts, text: str, postings: list[dict[str, Any]]) -> list[str]:
    """The ways the page offers to apply: 'link', 'form' and 'email', in that order.

    A 'form' is an application form: a form with a file upload (a CV), or a JobPosting that says
    `directApply`. A form without an upload may be a search box or a newsletter, so it is not
    counted (the page's `form_tag` fact still says whether any form tag exists).
    """
    methods = []
    web_links = [
        (href, label) for href, label in page.links if not href.lower().startswith("mailto:")
    ]
    if any(_APPLY_LABEL.search(label) or _APPLY_HREF.search(href) for href, label in web_links):
        methods.append("link")
    if (page.forms and page.file_inputs) or any(p.get("directApply") is True for p in postings):
        methods.append("form")
    if _email_apply(page, text):
        methods.append("email")
    return methods


def judge(job: dict[str, str], html: str, final_url: str, now: datetime | None = None) -> dict:
    """Judge one opened page against the job we were looking for. Pure: no network.

    Args:
        job: The job as `title`, `company` and `city`.
        html: The page's HTML.
        final_url: The address the page was served from, after redirects.
        now: The current time (a test passes a fixed one).

    Returns:
        The facts (`title_ok`, `company_ok`, `city_ok`, `closed`, `jsonld`, `ld_desc`, `apply`,
        `readable`, `apply_methods` such as 'link+email', `form_tag`) and a `verdict`. `apply` is
        the first of the methods, or 'none'.
    """
    now = now or datetime.now(UTC)
    page = PageFacts()
    page.feed(html)
    text = visible_text(html)
    postings = job_postings(page.json_ld)

    seen_titles = [page.title, *page.headings, page.meta.get("og:title", "")]
    seen_titles += [str(posting.get("title", "")) for posting in postings]
    organisations = " ".join(
        str(posting["hiringOrganization"].get("name", ""))
        for posting in postings
        if isinstance(posting.get("hiringOrganization"), dict)
    )
    place = (
        norm(" ".join([page.title, page.meta.get("og:site_name", ""), organisations, final_url]))
        + " "
        + norm(text[:6000])
    )
    city = norm(job["city"])
    methods = apply_methods(page, text, postings)

    facts = {
        "jsonld": bool(postings),
        "ld_desc": any(
            isinstance(p.get("description"), str) and len(p["description"]) >= 200 for p in postings
        ),
        "readable": len(text) > 400 or bool(postings),
        "title_ok": title_matches(job["title"], seen_titles),
        "company_ok": company_named(job["company"], place),
        "city_ok": bool(city) and city in norm(text[:20000] + " " + json.dumps(postings)[:5000]),
        "closed": any(_is_expired(p, now) for p in postings)
        or any(phrase in text.lower()[:20000] for phrase in CLOSED_PHRASES),
        "apply": (methods or ["none"])[0],
        "apply_methods": "+".join(methods) or "none",
        "form_tag": page.forms > 0,
    }
    if not facts["readable"]:
        verdict = "opens, nothing readable (probably JavaScript)"
    elif facts["closed"]:
        verdict = "closed or not found"
    elif facts["title_ok"] and facts["company_ok"]:
        verdict = "VERIFIED: right job, live"
    elif facts["title_ok"] or facts["company_ok"]:
        verdict = "opens, only part matches"
    else:
        verdict = "opens, but not this job"
    return facts | {"verdict": verdict}


class Robots:
    """robots.txt of each site, read once. A page is opened only if its site allows it."""

    def __init__(self, client: httpx.Client, pause: float = PAUSE_SECONDS) -> None:
        """Start empty."""
        self._client = client
        self._pause = pause
        self._parsers: dict[str, robotparser.RobotFileParser | None] = {}

    def allows(self, url: str) -> bool | None:
        """True or False, or None if the site's robots.txt cannot be read (a 5xx or no answer)."""
        parts = urlparse(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._parsers:
            self._parsers[base] = self._read(base)
            time.sleep(self._pause)
        parser = self._parsers[base]
        return None if parser is None else parser.can_fetch(ROBOTS_TOKEN, url)

    def _read(self, base: str) -> robotparser.RobotFileParser | None:
        parser = robotparser.RobotFileParser()
        try:
            response = self._client.get(base + "/robots.txt", timeout=10)
        except httpx.HTTPError:
            return None
        if response.status_code >= 500:
            return None
        # A missing robots.txt (4xx) means everything is allowed.
        parser.parse(response.text.splitlines() if response.status_code == 200 else [])
        return parser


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
