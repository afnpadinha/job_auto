"""Which hiring system a link belongs to, and how to read its public job list.

A company's jobs on a hiring system (Greenhouse, Lever, Ashby, Workable, Recruitee, Personio,
JOIN, SmartRecruiters) live at an address made from one short board name. `board_of` finds that
board in any link, `feed_url` gives the address of its public job list, and `parse_feed` turns
what that list answers into `Entry` rows (title, place, link and, where the system has one, the
address of the job's own record). Everything here is pure: no request is made, so nothing is
checked against a site's robots.txt here; the code that fetches does that.

SmartRecruiters and JOIN have no list we may use (SmartRecruiters' API disallows crawlers in its
robots.txt, JOIN has none), so `feed_url` gives none for them and their pages are read as pages.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse
from xml.etree import ElementTree

# A board name goes into a request address, so only a plain name is accepted.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_IDENT = re.compile(r"[A-Za-z0-9]+")  # a job id or shortcode: safe to put in an address
_GREENHOUSE_HOSTS = {"boards.greenhouse.io", "job-boards.greenhouse.io"}
_PERSONIO_SUFFIXES = ("jobs.personio.de", "jobs.personio.com")
SMARTRECRUITERS_HOSTS = {"jobs.smartrecruiters.com", "careers.smartrecruiters.com"}


@dataclass(frozen=True)
class Entry:
    """One job as a careers page lists it: its title, where, and its link."""

    title: str
    location: str
    url: str
    record: str = ""  # where the hiring system publishes this job's own record, if it does
    vendor: str = ""  # the hiring system the entry was listed on, if it is one


@dataclass(frozen=True)
class Board:
    """A company's list of jobs on a hiring system."""

    vendor: str
    name: str
    host: str


@dataclass
class Listing:
    """What one page showed: the jobs on it, the pages worth reading next, and a remark."""

    entries: list[Entry]
    follow: list[str] = field(default_factory=list)
    note: str = ""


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
    elif host in SMARTRECRUITERS_HOSTS:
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
    """Where the hiring system publishes the company's jobs, or None if it does not.

    SmartRecruiters has a job list API, but its robots.txt disallows every crawler except
    LinkedIn's (`Disallow: /` for `*`), so it is never asked: its careers pages are read as HTML.
    """
    name = board.name
    feeds = {
        "recruitee": f"https://{name}.recruitee.com/api/offers/",
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{name}/jobs",
        "lever": f"https://api.lever.co/v0/postings/{name}?mode=json",
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{name}",
        "workable": f"https://apply.workable.com/api/v1/widget/accounts/{name}",
        "personio": f"https://{name}.{board.host.split('.', 1)[-1]}/xml",
    }
    return feeds.get(board.vendor)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _items(payload: Any, key: str | None) -> list[Any]:
    items = payload.get(key) if key and isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ValueError(f"the answer has no list of jobs{f' under {key!r}' if key else ''}")
    return items


def _inner(value: Any, key: str) -> str:
    return _text(value.get(key)) if isinstance(value, dict) else ""


def _record_address(board: Board, job: dict[str, Any]) -> str:
    """Where the hiring system publishes this one job's own record, or "" if it has none."""
    if board.vendor == "greenhouse":
        ident = str(job.get("id") or "")
        pattern = "https://boards-api.greenhouse.io/v1/boards/{name}/jobs/{ident}"
    elif board.vendor == "workable":
        ident = str(job.get("shortcode") or "")
        pattern = "https://apply.workable.com/api/v2/accounts/{name}/jobs/{ident}"
    else:
        return ""
    return pattern.format(name=board.name, ident=ident) if _IDENT.fullmatch(ident) else ""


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
    else:
        raise ValueError(f"no job list reader for {board.vendor}")
    entries = [
        Entry(_text(t), _text(loc), _text(u), _record_address(board, job), board.vendor)
        for (t, loc, u), job in zip(rows, jobs, strict=True)
    ]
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
