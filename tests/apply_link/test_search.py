"""Tests for apply_link/search.py: the search service on a fake transport, and judging results.

No real network: a fake transport answers.
"""

import json

import httpx
import pytest

from job_scout.apply_link import search as sa
from job_scout.apply_link.links import domain_of
from job_scout.apply_link.search import (
    Hit,
    SearchResult,
    careers_payload,
    job_payload,
    judge_result,
    kind_of,
    make_searcher,
    start_from,
)
from job_scout.http import HttpError

# Shaped like an answer of the search service, with made-up companies.
SAMPLE = {
    "code": 200,
    "data": {
        "_type": "SearchResponse",
        "webPages": {
            "value": [
                {
                    "name": "Data Engineer @ Acme GmbH | Example Job Board",
                    "url": "https://jobs.example-board.com/companies/acme/jobs/1",
                    "snippet": "...",
                },
                {
                    "name": "Acme GmbH Data Engineer | SmartRecruiters",
                    "url": "https://jobs.smartrecruiters.com/AcmeGmbH/1000-data-engineer",
                    "snippet": "...",
                },
                {"name": "Careers at Acme", "url": "https://www.acme.example/careers"},
            ]
        },
    },
    "usage": {"input_tokens": 9, "output_tokens": 2368},
}
KEY = "test-key-123"


# Kept before any test patches `httpx.Client`, so the fake client can still be built from it.
_REAL_CLIENT = httpx.Client


def _client(handler) -> httpx.Client:
    return _REAL_CLIENT(transport=httpx.MockTransport(handler))


def test_build_payload_sends_filters_only_when_given() -> None:
    """An empty filter must not be sent at all."""
    assert sa.build_payload("q") == {"query": "q", "count": sa.RESULTS_PER_SEARCH}
    payload = sa.build_payload("q", include=["a.com"], exclude=["b.com"])
    assert payload["includeDomains"] == ["a.com"]
    assert payload["excludeDomains"] == ["b.com"]


def test_tag_hit_labels_platform_name_and_other() -> None:
    """ATS wins over NAME; a domain without the company's name is `other`."""
    ats = sa.Hit("t", "https://jobs.smartrecruiters.com/x", "jobs.smartrecruiters.com")
    own = sa.Hit("t", "https://acme.example/careers", "acme.example")
    board = sa.Hit("t", "https://builtin.com/job/1", "builtin.com")
    assert sa.tag_hit(ats, "Acme GmbH") == "ATS"
    assert sa.tag_hit(own, "Acme GmbH") == "NAME"
    assert sa.tag_hit(board, "Acme GmbH") == "other"
    assert sa.tag_hit(board, "") == "other"


def test_title_matches_ignores_case_spacing_and_site_suffix() -> None:
    """The same job with a site suffix matches; a different job does not."""
    wanted = "Data Engineer – Python (m/f/x)"
    assert sa.title_matches(wanted, "Acme GmbH Data Engineer - Python (m/f/x) | SmartRecruiters")
    assert sa.title_matches(wanted, "DATA ENGINEER PYTHON (m/f/x)")
    assert not sa.title_matches(wanted, "Senior Python Software Engineer")
    assert not sa.title_matches("", "anything")


def test_judge_orders_found_over_company_only_over_board_only() -> None:
    """Employer page with the same title beats the others; nothing useful gives none."""
    own = sa.Hit("t", "https://own.example/1", "own.example")
    board = sa.Hit("t", "https://board.example/1", "board.example")
    assert sa.judge_hits([(board, "other", True), (own, "NAME", True)]) == ("found", own.url)
    assert sa.judge_hits([(board, "other", True), (own, "ATS", False)]) == ("company only", own.url)
    assert sa.judge_hits([(board, "other", True)]) == ("board only", board.url)
    assert sa.judge_hits([(board, "other", False)]) == ("none", "")
    assert sa.judge_hits([]) == ("none", "")


def test_search_sends_key_and_body_and_parses_hits_and_tokens() -> None:
    """The key goes in the Authorization header, the query in the JSON body."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=SAMPLE)

    result = sa.search(_client(handler), KEY, sa.build_payload("hello"))

    assert seen[0].headers["Authorization"] == f"Bearer {KEY}"
    assert json.loads(seen[0].content)["query"] == "hello"
    assert [h.domain for h in result.hits] == [
        "jobs.example-board.com", "jobs.smartrecruiters.com", "acme.example",
    ]  # fmt: skip
    assert result.tokens == 2377


def test_search_raises_on_429() -> None:
    """A reached limit is an HttpError with status 429, so the caller can stop."""
    client = _client(lambda request: httpx.Response(429, json={"msg": "limit"}))
    with pytest.raises(HttpError) as caught:
        sa.search(client, KEY, sa.build_payload("q"))
    assert caught.value.status == 429


def test_search_rejects_an_unexpected_answer() -> None:
    """An answer of the wrong shape is rejected, not half-read."""
    client = _client(lambda request: httpx.Response(200, json={"data": "nope"}))
    with pytest.raises(HttpError) as caught:
        sa.search(client, KEY, sa.build_payload("q"))
    assert caught.value.kind == "bad_response"


def hit(url: str, title: str = "Careers") -> Hit:
    """A search result for a link."""
    return Hit(title=title, url=url, domain=domain_of(url))


# ---- labelling a result ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "title", "expected"),
    [
        ("https://jobs.ashbyhq.com/acme/123-dev", "Dev", "board"),
        ("https://acme.recruitee.com/o/dev", "Dev", "board"),
        ("https://jobs.workable.com/view/abc", "Dev", "ats other"),
        ("https://www.acme.example/careers", "Careers at Acme", "own careers page"),
        ("https://www.acme.example/about", "Karriere bei Acme", "own careers page"),
        ("https://www.acme.example/about", "About Acme", "own site"),
        ("https://www.unrelated.example/acme-jobs", "Acme jobs", "other"),
    ],
)
def test_a_result_is_labelled_by_where_it_is_and_what_it_looks_like(
    url: str, title: str, expected: str
) -> None:
    """Hiring-system boards, the company's careers page, its site, or something else."""
    assert kind_of(hit(url, title), "Acme GmbH") == expected


# ---- the page a company's careers crawl starts on ------------------------------------------


def test_the_start_is_a_board_before_an_own_page_before_a_site() -> None:
    """The start is a board before an own page before a site."""
    hits = [
        hit("https://www.acme.example/about", "About Acme"),
        hit("https://www.acme.example/careers", "Careers at Acme"),
        hit("https://jobs.ashbyhq.com/acme/123-dev", "Dev"),
    ]

    start = start_from(hits, "Acme GmbH")

    assert (start.url, start.kind) == ("https://jobs.ashbyhq.com/acme/123-dev", "board")


def test_an_own_careers_page_beats_an_own_site_whatever_their_rank() -> None:
    """An own careers page beats an own site whatever their rank."""
    hits = [
        hit("https://www.acme.example/about", "About"),
        hit("https://acme.example/jobs", "Jobs"),
    ]

    start = start_from(hits, "Acme GmbH")

    assert (start.url, start.kind) == ("https://acme.example/jobs", "own careers page")


def test_with_only_other_results_there_is_no_start() -> None:
    """With only other results there is no start."""
    assert start_from([hit("https://www.unrelated.example/acme-jobs", "Acme jobs")], "Acme") is None
    assert start_from([], "Acme") is None


# ---- what is sent, and judging an answer ---------------------------------------------------


def test_a_job_search_sends_its_words_and_leaves_job_boards_out() -> None:
    """A job search sends its words and leaves job boards out."""
    payload = job_payload("Data Engineer", "Acme GmbH", "Berlin")

    assert payload["query"] == "Data Engineer Acme GmbH Berlin"
    assert "linkedin.com" in payload["excludeDomains"]
    assert "includeDomains" not in payload


def test_a_careers_search_sends_the_company_name_only() -> None:
    """A careers search sends the company name only."""
    assert careers_payload("Acme GmbH")["query"] == "Acme GmbH careers"


def test_a_result_on_the_employers_domain_with_the_jobs_title_is_found() -> None:
    """A result on the employers domain with the jobs title is found."""
    result = SearchResult(
        [
            hit("https://jobs.board.example/1", "AI Engineer"),
            hit("https://acme.example/j/1", "AI Engineer | Acme"),
        ],
        tokens=7,
    )

    outcome = judge_result("AI Engineer", "Acme GmbH", result)

    assert (outcome.verdict, outcome.url, outcome.tokens) == (
        "found",
        "https://acme.example/j/1",
        7,
    )


def test_the_searcher_made_for_a_key_sends_that_key() -> None:
    """The searcher made for a key sends that key."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["authorization"])
        return httpx.Response(200, json=SAMPLE)

    result = make_searcher(_client(handler), KEY)({"query": "q"})

    assert seen == [f"Bearer {KEY}"]
    assert len(result.hits) == 3
