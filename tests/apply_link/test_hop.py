"""Tests for apply_link/hop.py: made-up answers from a fake board, no network."""

from typing import Any

import httpx
import pytest
from fakes import Server, fetcher_for, real_asks

from job_scout.apply_link.hop import (
    FOUND,
    NO_REDIRECT,
    NOT_A_WEB_ADDRESS,
    NOT_ON_BOARD,
    STAYS_ON_BOARD,
    apply_address,
    hop,
    on_board,
    without_board_tags,
)
from job_scout.apply_link.web import RATE_LIMITED, Fetcher, HostPacer, Robots

POSTING = "https://www.arbeitnow.com/jobs/companies/acme/python-dev-1"
GH = "https://job-boards.greenhouse.io/acme/jobs/55"


def redirect_to(location: str, status: int = 302) -> tuple[int, str, dict[str, str]]:
    """The answer of a board whose Apply button redirects."""
    return status, "", {"location": location}


def board(answer: Any, posting: str = POSTING) -> tuple[Fetcher, Server]:
    """A Fetcher on a fake internet where the posting's Apply address gives `answer`."""
    return fetcher_for({apply_address(posting): answer})


def ask(answer: Any, posting: str = POSTING) -> tuple[str | None, str]:
    """Hop on a posting whose Apply button gives `answer`: (link, reason)."""
    fetcher, _ = board(answer, posting)
    result = hop(fetcher, "key", posting)
    return result.link, result.reason


# ---- the address of the board ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (POSTING, True),
        ("https://arbeitnow.com/jobs/x", True),
        ("https://www.arbeitnow.co.uk/jobs/companies/a/b-1", True),
        ("https://www.arbeitnow.fr/jobs/companies/a/b-1", True),
        ("https://www.arbeitnow.ch/jobs/companies/a/b-1", True),
        ("https://www.arbeitnow.nl/jobs/companies/a/b-1", True),
        ("https://www.arbeitnow.de/jobs/x", False),
        ("https://arbeitnow.co.uk.evil.test/jobs/x", False),
        ("https://notarbeitnow.fr/jobs/x", False),
        ("http://www.arbeitnow.com/jobs/x", False),
        ("https://evilarbeitnow.com/jobs/x", False),
        ("https://arbeitnow.com.evil.test/jobs/x", False),
        ("https://acme.test/arbeitnow.com", False),
        ("not a link", False),
    ],
)
def test_only_an_https_address_on_the_board_counts(url: str, expected: bool) -> None:
    """Only an https address on the board counts."""
    assert on_board(url) is expected


# ---- the link without the board's tags ------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (f"{GH}?utm_source=arbeitnow.com&ref=arbeitnow.com", GH),
        (
            "https://acme.recruitee.com/o/dev?utm_source=arbeitnow.com&source=Arbeitnow",
            "https://acme.recruitee.com/o/dev",
        ),
        (
            "https://acme.test/job/7?gh_jid=7&utm_source=arbeitnow.com&ref=arbeitnow.com",
            "https://acme.test/job/7?gh_jid=7",
        ),
        (
            "https://join.com/companies/a/1-dev?pid=abc123",
            "https://join.com/companies/a/1-dev?pid=abc123",
        ),
        ("https://acme.test/job?ref=ARBEITNOW.COM", "https://acme.test/job"),
        ("https://acme.test/job?ref=arbeitnow%2Ecom&id=3", "https://acme.test/job?id=3"),
        ("https://acme.test/job?ref=%61rbeitnow.com&id=3", "https://acme.test/job?id=3"),
        ("https://Acme.test/job/?utm_campaign=x", "https://acme.test/job"),
        ("https://acme.test/job?ref=123", "https://acme.test/job?ref=123"),
        ("https://acme.test/job/arbeitnow-fan?id=3", "https://acme.test/job/arbeitnow-fan?id=3"),
    ],
)
def test_parameters_naming_the_board_are_dropped_and_the_others_stay(
    given: str, expected: str
) -> None:
    """Parameters naming the board are dropped and the others stay."""
    assert without_board_tags(given) == expected


# ---- the hop --------------------------------------------------------------------------------


def test_the_company_link_is_the_redirect_without_the_board_tags() -> None:
    """The company link is the redirect without the board tags."""
    answer = redirect_to(f"{GH}?utm_source=arbeitnow.com&ref=arbeitnow.com")

    assert ask(answer) == (GH, FOUND)


def test_it_asks_the_apply_address_once_and_does_not_follow_the_redirect() -> None:
    """It asks the apply address once and does not follow the redirect."""
    fetcher, server = board(redirect_to(GH))

    hop(fetcher, "key", POSTING + "/?utm_source=x")

    assert real_asks(server) == [POSTING + "/apply"]


def test_the_request_is_one_of_the_keys_requests() -> None:
    """The request is one of the keys requests."""
    fetcher, _ = board(redirect_to(GH))

    hop(fetcher, "key", POSTING)

    assert (fetcher.used("key"), fetcher.used("other")) == (1, 0)


def test_a_relative_redirect_stays_on_the_board_so_there_is_no_link() -> None:
    """A relative redirect stays on the board so there is no link."""
    assert ask(redirect_to("/jobs/other")) == (None, STAYS_ON_BOARD)


def test_a_redirect_back_to_the_board_is_no_link() -> None:
    """A redirect back to the board is no link."""
    assert ask(redirect_to("https://www.arbeitnow.com/jobs/x")) == (None, STAYS_ON_BOARD)


@pytest.mark.parametrize(
    "location", ["ftp://x.test/a", "javascript:1", "mailto:a@b.test", "http://[bad"]
)
def test_a_redirect_to_something_that_is_not_a_web_page_is_no_link(location: str) -> None:
    """A redirect to something that is not a web page is no link."""
    assert ask(redirect_to(location)) == (None, NOT_A_WEB_ADDRESS)


@pytest.mark.parametrize("answer", [(200, "ok"), (404, "gone"), (500, "error"), (302, "")])
def test_no_redirect_or_no_location_is_no_link(answer: tuple[int, str]) -> None:
    """No redirect or no location is no link."""
    assert ask(answer) == (None, NO_REDIRECT)


def test_an_answer_that_is_not_a_redirect_is_no_link_even_with_a_location() -> None:
    """An answer that is not a redirect is no link even with a location."""
    assert ask(redirect_to(GH, status=200)) == (None, NO_REDIRECT)


def test_a_429_is_reported_as_such_and_counted_against_the_board() -> None:
    """A 429 is reported as such and counted against the board."""
    fetcher, _ = board((429, "slow down"))

    result = hop(fetcher, "key", POSTING)

    assert (result.link, result.reason) == (None, RATE_LIMITED)
    assert fetcher.limits.blocked("www.arbeitnow.com") is False  # once is not enough
    hop(fetcher, "key", POSTING)
    assert fetcher.limits.blocked("www.arbeitnow.com") is True


def test_a_failed_request_is_reported_and_does_not_raise() -> None:
    """A failed request is reported and does not raise."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ConnectTimeout("slow")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    pacer = HostPacer(0)

    result = hop(Fetcher(client, Robots(client, pacer), pacer), "key", POSTING)

    assert (result.link, result.reason) == (None, "error: ConnectTimeout")


def test_a_board_whose_robots_txt_forbids_the_apply_address_is_not_asked() -> None:
    """A board whose robots txt forbids the apply address is not asked."""
    fetcher, server = fetcher_for(
        {
            "https://www.arbeitnow.com/robots.txt": "User-agent: *\nDisallow: /jobs/",
            POSTING + "/apply": redirect_to(GH),
        }
    )

    result = hop(fetcher, "key", POSTING)

    assert (result.link, result.reason) == (None, "robots.txt disallows")
    assert real_asks(server) == []


def test_an_address_that_is_not_on_the_board_is_never_asked() -> None:
    """An address that is not on the board is never asked."""
    fetcher, server = fetcher_for({"https://acme.test/jobs/1/apply": redirect_to(GH)})

    result = hop(fetcher, "key", "https://acme.test/jobs/1")

    assert (result.link, result.reason) == (None, NOT_ON_BOARD)
    assert server.asked == []


@pytest.mark.parametrize(
    ("posting", "expected"),
    [
        (POSTING, POSTING + "/apply"),
        (POSTING + "/", POSTING + "/apply"),
        (POSTING + "?utm_source=x", POSTING + "/apply"),
        ("https://acme.test/jobs/1", None),
        ("http://www.arbeitnow.com/jobs/x", None),
    ],
)
def test_the_apply_address_is_the_posting_address_plus_apply(
    posting: str, expected: str | None
) -> None:
    """The apply address is the posting address plus apply."""
    assert apply_address(posting) == expected


def test_a_posting_on_a_country_site_gets_its_company_link() -> None:
    """A posting on a country site gets its company link."""
    posting = "https://www.arbeitnow.co.uk/jobs/companies/acme/dev-1"
    answer = redirect_to(f"{GH}?utm_source=arbeitnow.co.uk&ref=arbeitnow.co.uk")

    assert ask(answer, posting) == (GH, FOUND)
