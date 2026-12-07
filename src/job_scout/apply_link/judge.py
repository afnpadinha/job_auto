"""Judge a job page, or the hiring system's own record of a job, against the job we want.

`judge` reads an opened page (pure: it makes no request): is it live and open, do its title,
company and place match, how can one apply (an Apply link, an application form with a file
upload, an email address), and does it carry structured `JobPosting` data. Its verdict is
`VERIFIED: right job, live` only when the title and the company both match and the page is open.

Some pages cannot be judged: they are drawn by JavaScript (nothing readable), or show the job
without the company's name. Greenhouse and Workable publish each job as JSON on a public
address, with its title, its place and whether it is live, and that does not depend on how the
company shows it, so `judge_record` judges that instead, in the same verdict words:

    Greenhouse  GET boards-api.greenhouse.io/v1/boards/<board>/jobs/<id>
                `title`, `company_name`, `location.name`, `offices`; a closed job answers 404
    Workable    GET apply.workable.com/api/v2/accounts/<board>/jobs/<shortcode>
                `title`, `state` ("published" when live), `location`, `description`,
                `requirements`; no company field, so the company's name has to be in the text

A verified record says nothing about how to apply.
"""

import json
import re
import unicodedata
from datetime import UTC, datetime
from difflib import SequenceMatcher
from html import unescape
from html.parser import HTMLParser
from typing import Any

TITLE_SIMILARITY = 0.85

# Words that are part of a company's legal form, not its name.
LEGAL_WORDS = {
    "gmbh", "ag", "se", "ug", "kg", "ltd", "limited", "inc", "llc", "bv", "nv", "sa", "sas",
    "sarl", "srl", "spa", "oy", "ab", "as", "aps", "co", "corp", "corporation", "plc", "mbh",
    "gbr", "ohg", "kgaa", "holding", "group", "e", "v",
}  # fmt: skip

MAX_429_PER_SITE = 2  # answers of 429 from one site, then it is not asked again

# Phrases a page shows when the vacancy is gone.
CLOSED_PHRASES = [
    "no longer available", "no longer accepting", "position has been filled", "job is closed",
    "not accepting applications", "this job has expired", "job has expired",
    "vacancy has been filled", "nicht mehr verfügbar", "stelle ist besetzt",
    "stelle wurde besetzt", "diese stelle ist nicht mehr", "page not found", "job not found",
    "posting is closed", "role has been filled",
]  # fmt: skip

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


RECORD_NOTE = "verified by the job record"


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _words(payload: dict[str, Any], *keys: str) -> str:
    """The plain text of some HTML fields (Greenhouse sends its HTML escaped)."""
    return " ".join(visible_text(unescape(_text(payload.get(key)))) for key in keys)


def _greenhouse(payload: dict[str, Any]) -> tuple[str, str, str, bool]:
    """Title, the text that has to name the company, the place, and whether the job is live."""
    location = payload.get("location")
    offices = payload.get("offices")
    names = [_text(location.get("name"))] if isinstance(location, dict) else []
    names += [_text(o.get("name")) for o in offices if isinstance(o, dict)] if offices else []
    # The company's own field only: a description can name any other company. A job that is
    # closed is not on the address at all (404), so an answer is a live job.
    return _text(payload.get("title")), _text(payload.get("company_name")), " ".join(names), True


def _workable(payload: dict[str, Any]) -> tuple[str, str, str, bool]:
    location = payload.get("location")
    place = (
        " ".join(_text(location.get(key)) for key in ("city", "region", "country"))
        if isinstance(location, dict)
        else ""
    )
    named_in = _words(payload, "description", "requirements", "benefits")
    return _text(payload.get("title")), named_in, place, payload.get("state") == "published"


def judge_record(vendor: str, text: str, job: dict[str, str]) -> dict[str, Any]:
    """Judge a job's record (the JSON text) against the job we were looking for. Pure.

    Args:
        vendor: `greenhouse` or `workable`.
        text: The record as the hiring system sent it.
        job: The job as `title`, `company` and `city`.

    Returns:
        The facts (`title_ok`, `company_ok`, `city_ok`, `live`) and a `verdict` in the words of
        `verify_pages.judge`: `VERIFIED: right job, live` when the job is live, its title matches
        and the company is named; otherwise why not.
    """
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    readers = {"greenhouse": _greenhouse, "workable": _workable}
    if not isinstance(payload, dict) or vendor not in readers:
        return {"verdict": "record unreadable"}
    title, named_in, place, live = readers[vendor](payload)
    facts = {
        "title_ok": title_matches(job["title"], [title]),
        "company_ok": company_named(job["company"], norm(named_in)),
        "city_ok": bool(norm(job["city"])) and norm(job["city"]) in norm(place),
        "live": live,
    }
    if not title:
        verdict = "record unreadable"
    elif not live:
        verdict = "closed or not found"
    elif facts["title_ok"] and facts["company_ok"]:
        verdict = "VERIFIED: right job, live"
    elif facts["title_ok"] or facts["company_ok"]:
        verdict = "record: only part matches"
    else:
        verdict = "record: not this job"
    return facts | {"verdict": verdict}
