"""Tests for board_hop.py: made-up answers from a fake board, no network."""

import httpx
import pytest
from board_hop import (
    FAILED,
    FOUND,
    NO_REDIRECT,
    NOT_A_WEB_ADDRESS,
    NOT_ON_BOARD,
    RATE_LIMITED,
    STAYS_ON_BOARD,
    apply_address,
    hop,
    on_board,
    without_board_tags,
)

POSTING = "https://www.arbeitnow.com/jobs/companies/acme/python-dev-1"
GH = "https://job-boards.greenhouse.io/acme/jobs/55"


def client(handler) -> httpx.Client:  # type: ignore[no-untyped-def]
    """A client that talks to a fake board."""
    return httpx.Client(transport=httpx.MockTransport(handler))


def redirect_to(location: str, status: int = 302):  # type: ignore[no-untyped-def]
    """A fake board whose Apply button redirects."""
    return lambda request: httpx.Response(status, headers={"location": location})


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
    result = hop(client(redirect_to(f"{GH}?utm_source=arbeitnow.com&ref=arbeitnow.com")), POSTING)

    assert (result.link, result.reason) == (GH, FOUND)


def test_it_asks_the_apply_address_once_and_does_not_follow_the_redirect() -> None:
    """It asks the apply address once and does not follow the redirect."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": GH})

    hop(client(handler), POSTING + "/?utm_source=x")

    assert seen == [POSTING + "/apply"]


def test_a_relative_redirect_stays_on_the_board_so_there_is_no_link() -> None:
    """A relative redirect stays on the board so there is no link."""
    result = hop(client(redirect_to("/jobs/other")), POSTING)

    assert (result.link, result.reason) == (None, STAYS_ON_BOARD)


def test_a_redirect_back_to_the_board_is_no_link() -> None:
    """A redirect back to the board is no link."""
    result = hop(client(redirect_to("https://www.arbeitnow.com/jobs/x")), POSTING)

    assert (result.link, result.reason) == (None, STAYS_ON_BOARD)


@pytest.mark.parametrize(
    "location", ["ftp://x.test/a", "javascript:1", "mailto:a@b.test", "http://[bad"]
)
def test_a_redirect_to_something_that_is_not_a_web_page_is_no_link(location: str) -> None:
    """A redirect to something that is not a web page is no link."""
    result = hop(client(redirect_to(location)), POSTING)

    assert (result.link, result.reason) == (None, NOT_A_WEB_ADDRESS)


@pytest.mark.parametrize(
    "response",
    [httpx.Response(200, text="ok"), httpx.Response(404), httpx.Response(302)],
)
def test_no_redirect_or_no_location_is_no_link(response: httpx.Response) -> None:
    """No redirect or no location is no link."""
    result = hop(client(lambda request: response), POSTING)

    assert (result.link, result.reason) == (None, NO_REDIRECT)


def test_an_answer_that_is_not_a_redirect_is_no_link_even_with_a_location() -> None:
    """An answer that is not a redirect is no link even with a location."""
    result = hop(client(redirect_to(GH, status=200)), POSTING)

    assert (result.link, result.reason) == (None, NO_REDIRECT)


def test_a_429_is_reported_as_such() -> None:
    """A 429 is reported as such."""
    result = hop(client(lambda request: httpx.Response(429)), POSTING)

    assert (result.link, result.reason) == (None, RATE_LIMITED)


def test_a_failed_request_is_reported_and_does_not_raise() -> None:
    """A failed request is reported and does not raise."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow")

    result = hop(client(handler), POSTING)

    assert (result.link, result.reason) == (None, FAILED)


def test_an_address_that_is_not_on_the_board_is_never_asked() -> None:
    """An address that is not on the board is never asked."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": GH})

    result = hop(client(handler), "https://acme.test/jobs/1")

    assert (result.link, result.reason) == (None, NOT_ON_BOARD)
    assert seen == []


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
    redirect = redirect_to(f"{GH}?utm_source=arbeitnow.co.uk&ref=arbeitnow.co.uk")

    result = hop(client(redirect), posting)

    assert (result.link, result.reason) == (GH, FOUND)
