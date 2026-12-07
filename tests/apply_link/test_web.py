"""Tests for apply_link/web.py: the polite fetcher, on a fake internet. No network."""

import json
import threading
from typing import Any

import httpx
import pytest
from fakes import Server, fetcher_for, real_asks

from job_scout.apply_link.web import (
    Fetcher,
    HostPacer,
    Robots,
    SiteLimits,
    host_of,
    is_public,
)

# ---- addresses -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/x", "http://127.0.0.1/x", "http://10.0.0.5/x", "http://192.168.1.1/x",
        "http://169.254.169.254/latest", "http://[::1]/x", "http://printer.local/x",
        "http://db.internal/x", "ftp://example.com/x", "javascript:alert(1)", "/relative", "",
    ],
)  # fmt: skip
def test_addresses_that_are_not_on_the_open_internet_are_not_public(url: str) -> None:
    """Addresses that are not on the open internet are not public."""
    assert not is_public(url)


@pytest.mark.parametrize("url", ["https://example.com/x", "http://8.8.8.8/x", "https://a.b.de"])
def test_ordinary_addresses_are_public(url: str) -> None:
    """Ordinary addresses are public."""
    assert is_public(url)


# ---- the requests --------------------------------------------------------------------------


def test_a_page_is_fetched_after_its_robots_txt() -> None:
    """A page is fetched after its robots txt."""
    fetcher, server = fetcher_for({"https://acme.com/c": "hello"})

    got = fetcher.get("acme", "https://acme.com/c")

    assert got.ok
    assert (got.text, got.final_url) == ("hello", "https://acme.com/c")
    assert server.asked == ["https://acme.com/robots.txt", "https://acme.com/c"]


def test_a_feed_is_fetched_without_reading_robots_txt() -> None:
    """A feed is fetched without reading robots txt."""
    fetcher, server = fetcher_for({"https://api.x.com/jobs": "[]"})

    assert fetcher.get("acme", "https://api.x.com/jobs", feed=True).ok
    assert server.asked == ["https://api.x.com/jobs"]


def test_a_page_the_robots_txt_forbids_is_not_requested() -> None:
    """A page the robots txt forbids is not requested."""
    fetcher, server = fetcher_for(
        {"https://acme.com/robots.txt": "User-agent: *\nDisallow: /c", "https://acme.com/c": "x"}
    )

    got = fetcher.get("acme", "https://acme.com/c")

    assert got.reason == "robots.txt disallows"
    assert real_asks(server) == []


@pytest.mark.parametrize("url", ["http://localhost/x", "http://169.254.169.254/x", "ftp://a.com/x"])
def test_an_address_that_is_not_public_is_never_requested(url: str) -> None:
    """An address that is not public is never requested."""
    fetcher, server = fetcher_for({})

    got = fetcher.get("acme", url, feed=True)

    assert got.reason == "address is not public"
    assert server.asked == []


def test_a_redirect_is_followed_by_hand_and_the_final_address_is_kept() -> None:
    """A redirect is followed by hand and the final address is kept."""
    fetcher, _ = fetcher_for(
        {
            "https://acme.com/a": (301, "", {"location": "/b"}),
            "https://acme.com/b": "arrived",
        }
    )

    got = fetcher.get("acme", "https://acme.com/a")

    assert (got.text, got.final_url) == ("arrived", "https://acme.com/b")


def test_a_redirect_to_a_private_address_is_not_followed() -> None:
    """A redirect to a private address is not followed."""
    fetcher, server = fetcher_for(
        {"https://acme.com/a": (302, "", {"location": "http://192.168.0.1/admin"})}
    )

    got = fetcher.get("acme", "https://acme.com/a")

    assert got.reason == "address is not public"
    assert real_asks(server) == ["https://acme.com/a"]


def test_a_redirect_loop_stops() -> None:
    """A redirect loop stops."""
    fetcher, server = fetcher_for({"https://acme.com/a": (302, "", {"location": "/a"})}, cap=50)

    got = fetcher.get("acme", "https://acme.com/a")

    assert got.reason == "too many redirects"
    assert len(real_asks(server)) == 6


def test_a_redirect_to_a_bad_address_is_a_reason_not_a_crash() -> None:
    """A redirect to a bad address is a reason, not a crash."""
    fetcher, _ = fetcher_for({"https://acme.com/a": (302, "", {"location": "http://[bad"})})

    got = fetcher.get("acme", "https://acme.com/a")

    assert got.reason == "not a web address"


def test_an_address_httpx_cannot_make_a_request_from_is_a_reason_not_a_crash() -> None:
    """An address httpx cannot make a request from is a reason, not a crash."""
    fetcher, _ = fetcher_for({})

    got = fetcher.get("acme", "https://acme.com/" + "a" * 70_000)

    assert got.reason == "not a web address"


def test_without_following_the_first_redirect_is_the_answer() -> None:
    """Without following, the first redirect is the answer, with its status and location."""
    fetcher, server = fetcher_for(
        {
            "https://acme.com/a": (302, "", {"location": "/b"}),
            "https://acme.com/b": "arrived",
        }
    )

    got = fetcher.get("acme", "https://acme.com/a", follow=False)

    assert (got.ok, got.status, got.location, got.final_url) == (
        True,
        302,
        "/b",
        "https://acme.com/a",
    )
    assert real_asks(server) == ["https://acme.com/a"]


def test_without_following_the_other_answers_are_the_same_as_ever() -> None:
    """Without following, a page and an error answer as they always did."""
    fetcher, _ = fetcher_for({"https://acme.com/page": "hello", "https://acme.com/gone": (410, "")})

    page = fetcher.get("acme", "https://acme.com/page", follow=False)
    gone = fetcher.get("acme", "https://acme.com/gone", follow=False)

    assert (page.text, page.status, page.location) == ("hello", 200, "")
    assert (gone.reason, gone.status) == ("HTTP 410", 410)


def test_without_following_robots_txt_the_cap_and_the_429_count_still_apply() -> None:
    """Without following, robots.txt, the cap and the 429 count still apply."""
    pages = {
        "https://acme.com/robots.txt": "User-agent: *\nDisallow: /private",
        "https://acme.com/private": (302, "", {"location": "/x"}),
        "https://acme.com/slow": (429, "slow down"),
    }
    fetcher, server = fetcher_for(pages, cap=1)

    private = fetcher.get("acme", "https://acme.com/private", follow=False)
    slow = fetcher.get("acme", "https://acme.com/slow", follow=False)
    over = fetcher.get("acme", "https://acme.com/slow", follow=False)

    assert private.reason == "robots.txt disallows"
    assert (slow.reason, slow.status) == ("rate limited (429)", 429)
    assert over.reason == "request cap reached"
    assert real_asks(server) == ["https://acme.com/slow"]


def test_the_cap_counts_every_request_of_a_company_and_not_other_companies() -> None:
    """The cap counts every request of a company and not other companies."""
    pages = {f"https://acme.com/{n}": "x" for n in range(5)}
    fetcher, server = fetcher_for(pages, cap=3)

    reasons = [fetcher.get("acme", f"https://acme.com/{n}").reason for n in range(5)]
    other = fetcher.get("other", "https://acme.com/0")

    assert reasons == ["", "", "", "request cap reached", "request cap reached"]
    assert other.ok
    assert len(real_asks(server)) == 4


def test_robots_files_do_not_count_against_the_cap() -> None:
    """Robots files do not count against the cap."""
    fetcher, _ = fetcher_for({"https://acme.com/1": "x", "https://beta.com/1": "x"}, cap=2)

    assert fetcher.get("acme", "https://acme.com/1").ok
    assert fetcher.get("acme", "https://beta.com/1").ok


@pytest.mark.parametrize(
    ("status", "reason"), [(404, "HTTP 404"), (500, "HTTP 500"), (403, "HTTP 403")]
)
def test_an_error_answer_is_a_reason_not_a_crash(status: int, reason: str) -> None:
    """An error answer is a reason not a crash."""
    fetcher, _ = fetcher_for({"https://acme.com/c": (status, "x")})

    assert fetcher.get("acme", "https://acme.com/c").reason == reason


def test_a_connection_error_is_a_reason_not_a_crash() -> None:
    """A connection error is a reason not a crash."""

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    fetcher = Fetcher(client, Robots(client, HostPacer(0)), HostPacer(0))

    assert fetcher.get("acme", "https://acme.com/c", feed=True).reason == "error: ConnectError"


def test_a_site_that_answered_429_twice_is_not_asked_again_but_other_sites_are() -> None:
    """A site that answered 429 twice is not asked again but other sites are."""
    fetcher, server = fetcher_for(
        {"https://acme.com/c": (429, "slow down"), "https://beta.com/c": "<html>ok</html>"}
    )

    first = fetcher.get("acme", "https://acme.com/c")
    second = fetcher.get("acme", "https://acme.com/c")
    third = fetcher.get("acme", "https://acme.com/c")
    other = fetcher.get("beta", "https://beta.com/c")

    assert [first.reason, second.reason, third.reason] == ["rate limited (429)"] * 3
    assert real_asks(server).count("https://acme.com/c") == 2  # the third was not sent
    assert other.text == "<html>ok</html>"


def test_one_answer_of_429_does_not_block_the_site() -> None:
    """One answer of 429 does not block the site."""
    fetcher, server = fetcher_for({"https://acme.com/c": (429, "slow down")})

    fetcher.get("acme", "https://acme.com/c")
    fetcher.get("acme", "https://acme.com/other")

    assert "https://acme.com/other" in real_asks(server)


def test_a_feed_may_be_far_bigger_than_a_page() -> None:
    """A feed may be far bigger than a page."""
    big = json.dumps({"jobs": [{"title": "x" * 100}] * 30_000})  # about 3 MB
    fetcher, _ = fetcher_for({"https://api.x.com/jobs": big, "https://acme.com/p": big})

    assert len(fetcher.get("acme", "https://api.x.com/jobs", feed=True).text) == len(big)
    assert len(fetcher.get("acme", "https://acme.com/p").text) < len(big)


# ---- 429 counting shared by the steps ------------------------------------------------------


def test_a_site_is_blocked_after_as_many_429s_as_allowed_and_only_that_site() -> None:
    """A site is blocked after as many 429s as allowed and only that site."""
    limits = SiteLimits(maximum=2)

    limits.record("a.test")
    assert not limits.blocked("a.test")
    limits.record("a.test")

    assert limits.blocked("a.test")
    assert not limits.blocked("b.test")


def test_the_default_allows_two_429s() -> None:
    """The default allows two 429s."""
    limits = SiteLimits()
    limits.record("a.test")

    assert not limits.blocked("a.test")
    limits.record("a.test")
    assert limits.blocked("a.test")


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://Jobs.Lever.co/acme/1?x=1", "jobs.lever.co"),
        ("not a link", ""),
        ("", ""),
        ("/a/b", ""),
    ],
)
def test_the_host_of_an_address(url: str, host: str) -> None:
    """The host of an address."""
    assert host_of(url) == host


# ---- the pause between requests, per host --------------------------------------------------


class Clock:
    """A clock the test moves by hand, and a sleep that moves it."""

    def __init__(self) -> None:
        """Start at zero with nothing slept."""
        self.now = 0.0
        self.slept: list[float] = []
        self._lock = threading.Lock()

    def time(self) -> float:
        """The current time."""
        with self._lock:
            return self.now

    def sleep(self, seconds: float) -> None:
        """Record a sleep without waiting."""
        with self._lock:
            self.slept.append(seconds)


def test_the_first_request_to_a_host_does_not_wait_and_the_next_one_waits_a_pause() -> None:
    """The first request to a host does not wait and the next one waits a pause."""
    clock = Clock()
    pacer = HostPacer(1.5, sleep=clock.sleep, clock=clock.time)

    pacer.wait("a.test")
    pacer.wait("a.test")

    assert clock.slept == [1.5]


def test_another_host_does_not_wait_for_the_first() -> None:
    """Another host does not wait for the first."""
    clock = Clock()
    pacer = HostPacer(1.5, sleep=clock.sleep, clock=clock.time)

    pacer.wait("a.test")
    pacer.wait("b.test")

    assert clock.slept == []


def test_no_wait_is_left_once_the_pause_has_passed() -> None:
    """No wait is left once the pause has passed."""
    clock = Clock()
    pacer = HostPacer(1.5, sleep=clock.sleep, clock=clock.time)

    pacer.wait("a.test")
    clock.now = 2.0
    pacer.wait("a.test")

    assert clock.slept == []


def test_threads_asking_the_same_host_at_once_each_get_their_own_turn() -> None:
    """Threads asking the same host at once each get their own turn."""
    clock = Clock()
    pacer = HostPacer(1.0, sleep=clock.sleep, clock=clock.time)
    start = threading.Barrier(6)

    def ask() -> None:
        start.wait()
        pacer.wait("a.test")

    threads = [threading.Thread(target=ask) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(clock.slept) == [1.0, 2.0, 3.0, 4.0, 5.0]  # one went at once, then a pause apart


def test_the_fetcher_pauses_between_two_requests_to_one_site_only() -> None:
    """The fetcher pauses between two requests to one site only."""
    clock = Clock()
    pacer = HostPacer(1.5, sleep=clock.sleep, clock=clock.time)
    server = Server({"https://a.test/1": "x", "https://a.test/2": "x", "https://b.test/1": "x"})
    client = httpx.Client(transport=httpx.MockTransport(server))
    fetcher = Fetcher(client, Robots(client, pacer), pacer)

    fetcher.get("c", "https://a.test/1", feed=True)
    fetcher.get("c", "https://a.test/2", feed=True)
    fetcher.get("c", "https://b.test/1", feed=True)

    assert clock.slept == [1.5]


# ---- shared by several threads -------------------------------------------------------------


def run_in_threads(count: int, work: Any) -> None:
    """Run `work(index)` in `count` threads that all start together, and wait for them."""
    start = threading.Barrier(count)

    def go(index: int) -> None:
        start.wait()
        work(index)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def test_a_company_cap_holds_when_many_threads_spend_it_together() -> None:
    """A company cap holds when many threads spend it together."""
    fetcher, server = fetcher_for({"https://a.test/x": "ok"}, cap=5)
    answers: list[str] = []

    run_in_threads(
        20, lambda _: answers.append(fetcher.get("acme", "https://a.test/x", feed=True).reason)
    )

    assert answers.count("") == 5
    assert answers.count("request cap reached") == 15
    assert len(server.asked) == 5
    assert fetcher.used("acme") == 5


def test_the_cap_of_one_company_is_not_spent_by_another() -> None:
    """The cap of one company is not spent by another."""
    fetcher, _ = fetcher_for({"https://a.test/x": "ok"}, cap=2)

    run_in_threads(8, lambda i: fetcher.get(f"company{i % 2}", "https://a.test/x", feed=True))

    assert (fetcher.used("company0"), fetcher.used("company1")) == (2, 2)


def test_429_answers_from_many_threads_are_all_counted() -> None:
    """429 answers from many threads are all counted."""
    limits = SiteLimits(maximum=40)

    run_in_threads(40, lambda _: limits.record("a.test"))
    assert limits.blocked("a.test")

    fewer = SiteLimits(maximum=40)
    run_in_threads(39, lambda _: fewer.record("a.test"))
    assert not fewer.blocked("a.test")


def test_robots_txt_is_read_once_even_when_many_threads_ask_at_the_same_time() -> None:
    """Robots txt is read once even when many threads ask at the same time."""
    reads: list[str] = []
    second_reader = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        """Hold the first reader until a second one shows up (or a moment passes)."""
        reads.append(str(request.url))
        if len(reads) > 1:
            second_reader.set()
        second_reader.wait(timeout=0.3)
        return httpx.Response(200, text="User-agent: *\nDisallow: /private")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    robots = Robots(client, HostPacer(0))
    answers: list[bool | None] = []

    run_in_threads(12, lambda _: answers.append(robots.allows("https://a.test/private")))

    assert answers == [False] * 12
    assert reads == ["https://a.test/robots.txt"]
