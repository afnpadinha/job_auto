"""The search service (LangSearch): ask it for a job's or a company's pages and judge the answer.

`search` makes one call and checks the answer's shape with pydantic. The rest is pure: label each
result by where it is (`tag_hit`, `kind_of`), say whether its title is the job's title, and pick
the best one (`judge_hits`) or the page to start a company's careers search on (`start_from`).
The only things sent to the service are a job's title, company and city, or a company's name.
The key is read by the caller from the environment (`KEY_VARIABLE`) and never printed.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ValidationError

from job_scout.apply_link.careers import Start
from job_scout.apply_link.links import (
    ATS_DOMAINS,
    BOARD_DOMAINS,
    CAREER_WORDS,
    careers_url_from,
    domain_of,
    on_domain,
)
from job_scout.http import HttpError, request_json

SEARCH_URL = "https://api.langsearch.com/v1/web-search"
KEY_VARIABLE = "LANGSEARCH_API_KEY"
TITLE_SIMILARITY = 0.85  # how alike two titles must be to count as the same job
RESULTS_PER_SEARCH = 5  # each result carries a long text, and the text is what uses the allowance


class _Page(BaseModel):
    name: str
    url: str


class _WebPages(BaseModel):
    value: list[_Page] = []


class _Data(BaseModel):
    webPages: _WebPages = _WebPages()  # noqa: N815 - the service's own field name


class _Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class _SearchResponse(BaseModel):
    data: _Data
    usage: _Usage = _Usage()


@dataclass(frozen=True)
class Hit:
    """One search result."""

    title: str
    url: str
    domain: str


@dataclass(frozen=True)
class SearchResult:
    """What one search returned and what it cost in tokens."""

    hits: list[Hit]
    tokens: int


def build_payload(
    query: str, *, include: list[str] | None = None, exclude: list[str] | None = None
) -> dict[str, Any]:
    """Build the request body. Domain filters are sent only when given."""
    payload: dict[str, Any] = {"query": query, "count": RESULTS_PER_SEARCH}
    if include:
        payload["includeDomains"] = include
    if exclude:
        payload["excludeDomains"] = exclude
    return payload


def _letters(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def tag_hit(hit: Hit, company: str) -> str:
    """Label a result: ATS (a recruiting platform), NAME (the company's name is in the domain)."""
    if on_domain(hit.domain, ATS_DOMAINS):
        return "ATS"
    first_word = _letters(company.split()[0]) if company.split() else ""
    return "NAME" if first_word and first_word in _letters(hit.domain) else "other"


def search(client: httpx.Client, api_key: str, payload: dict[str, Any]) -> SearchResult:
    """Run one search.

    Raises:
        HttpError: If the call fails, the status is an error (429 means a limit was reached),
            or the answer does not have the expected shape.
    """
    answer = request_json(
        client, "POST", SEARCH_URL, json=payload, headers={"Authorization": f"Bearer {api_key}"}
    )
    try:
        parsed = _SearchResponse.model_validate(answer)
    except ValidationError as error:
        raise HttpError(
            "bad_response", f"unexpected answer from the search service ({error.error_count()})"
        ) from error
    hits = [Hit(p.name, p.url, domain_of(p.url)) for p in parsed.data.webPages.value]
    return SearchResult(hits, parsed.usage.input_tokens + parsed.usage.output_tokens)


def title_matches(wanted: str, found: str) -> bool:
    """True if a result's title is the alert's title, ignoring case, spacing and a site suffix."""
    wanted_letters, found_letters = _letters(wanted), _letters(found)
    if not wanted_letters or not found_letters:
        return False
    # Result titles add the company or site ("... | SmartRecruiters"), so containment counts.
    if wanted_letters in found_letters:
        return True
    return SequenceMatcher(None, wanted_letters, found_letters).ratio() >= TITLE_SIMILARITY


def judge_hits(marked: list[tuple[Hit, str, bool]]) -> tuple[str, str]:
    """Sum up one search: how good is the best result, and which link is it.

    Args:
        marked: Each result with its tag (see `tag_hit`) and whether its title matched.

    Returns:
        (verdict, url). The verdict is "found" (employer's page, same title), "company only"
        (employer's page, other title), "board only" (same title, but on some other site) or
        "none". The url is empty for "none".
    """
    for verdict, wanted_employer, wanted_match in [
        ("found", True, True),
        ("company only", True, False),
        ("board only", False, True),
    ]:
        for hit, tag, matched in marked:
            if (tag != "other") == wanted_employer and matched == wanted_match:
                return verdict, hit.url
    return "none", ""


@dataclass(frozen=True)
class Outcome:
    """One search for one row: every result marked, the verdict on the best one, the cost."""

    marked: list[tuple[Hit, str, bool]]  # each hit with its tag and whether its title matched
    verdict: str
    url: str
    tokens: int


def judge_result(title: str, company: str, result: SearchResult) -> Outcome:
    """Mark every result of a search for one job and judge the best. Pure: no network."""
    marked = [(hit, tag_hit(hit, company), title_matches(title, hit.title)) for hit in result.hits]
    verdict, url = judge_hits(marked)
    return Outcome(marked, verdict, url, result.tokens)


Searcher = Callable[[dict[str, Any]], SearchResult]  # runs one search; raises HttpError


def make_searcher(client: httpx.Client, api_key: str) -> Searcher:
    """A function that runs one search of the service with this key."""
    return lambda payload: search(client, api_key, payload)


def job_payload(title: str, company: str, city: str) -> dict[str, Any]:
    """The search for one job: its own words, with job boards and aggregators left out."""
    return build_payload(f"{title} {company} {city}", exclude=BOARD_DOMAINS)


def careers_payload(company: str) -> dict[str, Any]:
    """The search for a company's careers page, with job boards and aggregators left out."""
    return build_payload(f"{company} careers", exclude=BOARD_DOMAINS)


def kind_of(hit: Hit, company: str) -> str:
    """Label a result by where it is and what it looks like.

    Returns:
        'board' (a company's list on a hiring system), 'ats other' (a hiring system page with no
        company board in it), 'own careers page', 'own site' or 'other'.
    """
    tag = tag_hit(hit, company)
    if tag == "ATS":
        return "board" if careers_url_from(hit.url) else "ats other"
    if tag == "NAME":
        path = urlparse(hit.url).path
        return "own careers page" if CAREER_WORDS.search(path + " " + hit.title) else "own site"
    return "other"


# A hiring-system board is better than the company's own careers page, which is better than its
# site. Anything else (aggregators, other companies) is not used.
START_ORDER = ("board", "own careers page", "own site")


def start_from(hits: list[Hit], company: str) -> Start | None:
    """The page to begin a company's careers crawl on, from its search results in rank order."""
    kinds = [kind_of(hit, company) for hit in hits]
    for kind in START_ORDER:
        for hit, hit_kind in zip(hits, kinds, strict=True):
            if hit_kind == kind:
                return Start(hit.url, kind)
    return None
