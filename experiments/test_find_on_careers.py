"""Tests for find_on_careers.py, on made-up pages and a fake HTTP server. No network.

Run with: uv run pytest experiments
"""

import csv
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from find_on_careers import (
    FOUND,
    MAX_JOIN_PAGES,
    NO_START,
    NOT_LISTED,
    NOT_VERIFIED,
    UNREADABLE,
    Crawl,
    Fetcher,
    Job,
    Start,
    html_listing,
    is_public,
    pick,
    pick_start,
    read_search_results,
    search_company,
    summary,
    unsolved_jobs,
)
from verify_pages import Robots
from verify_record import RECORD_NOTE

from job_scout.apply_link.boards import Entry

JOB = Job("1", "arbeitnow", "Python Developer (m/f/d)", "Acme GmbH", "Hamburg")
FILLER = "We build software for logistics. " * 20


def job_page(title: str = "Python Developer", city: str = "Hamburg", company: str = "Acme") -> str:
    """A made-up job page that the judge will call VERIFIED for JOB."""
    return (
        f"<html><head><title>{title} - {company}</title></head><body><h1>{title}</h1>"
        f"<p>{FILLER} {city}. {company}.</p></body></html>"
    )


def links(*pairs: tuple[str, str]) -> str:
    """A made-up careers page: just the links, as (address, label)."""
    body = "".join(f'<a href="{href}">{label}</a>' for href, label in pairs)
    return f"<html><body>{body}</body></html>"


class Server:
    """A fake internet: answers by address, and remembers every address asked."""

    def __init__(self, pages: dict[str, Any]) -> None:
        """`pages` maps an address to a body, or to (status, body) or (status, body, headers)."""
        self.pages = pages
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer one request."""
        url = str(request.url)
        self.asked.append(url)
        answer = self.pages.get(url, (404, "not found"))
        if isinstance(answer, str):
            answer = (200, answer)
        status, body, *rest = answer
        headers = rest[0] if rest else {}
        data = body.encode()
        # Sent in pieces, as a real server does, so the size limit has something to cut.
        pieces = (data[start : start + 65_536] for start in range(0, len(data), 65_536))
        return httpx.Response(status, content=pieces, headers=headers)


def fetcher_for(pages: dict[str, Any], cap: int = 6) -> tuple[Fetcher, Server]:
    """A Fetcher that talks to a fake internet, with no waiting."""
    server = Server(pages)
    client = httpx.Client(transport=httpx.MockTransport(server))
    return Fetcher(client, Robots(client, pause=0), pause=0, cap=cap), server


def real_asks(server: Server) -> list[str]:
    """What was asked, without the robots.txt files."""
    return [url for url in server.asked if not url.endswith("/robots.txt")]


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


# ---- ordinary pages ------------------------------------------------------------------------


def test_every_link_with_a_label_is_an_entry_with_an_absolute_address() -> None:
    """Every link with a label is an entry with an absolute address."""
    html = links(("/jobs/1", "Python Developer"), ("#top", "Top"), ("mailto:a@b.c", "Mail"))

    listing = html_listing("https://acme.com/careers", html, set())

    assert listing.entries == [Entry("Python Developer", "", "https://acme.com/jobs/1")]


def test_a_link_without_a_label_and_a_repeated_link_are_left_out() -> None:
    """A link without a label and a repeated link are left out."""
    html = links(("/a", ""), ("/b", "B"), ("/b", "B again"))

    assert [e.url for e in html_listing("https://acme.com/", html, set()).entries] == [
        "https://acme.com/b"
    ]


def test_a_page_with_no_links_says_so() -> None:
    """A page with no links says so."""
    listing = html_listing("https://acme.com/careers", "<html><body>JS only</body></html>", set())

    assert listing.entries == []
    assert "no links" in listing.note


def test_it_follows_one_new_board_and_up_to_three_job_lists_of_the_same_site() -> None:
    """It follows one new board and up to three job lists of the same site."""
    html = links(
        ("https://jobs.lever.co/acme", "Our jobs"),
        ("https://jobs.lever.co/acme/123", "Dev"),  # the same board again
        ("https://boards.greenhouse.io/acme", "More jobs"),
        ("/careers/engineering", "Engineering"),
        ("/jobs/berlin", "Berlin"),
        ("/karriere/stellen", "Stellen"),
        ("/jobs/remote", "Remote"),
        ("/about", "About us"),
        ("https://other.com/careers", "Careers elsewhere"),
    )

    listing = html_listing("https://acme.com/careers", html, set())

    assert listing.follow == [
        "https://jobs.lever.co/acme",
        "https://acme.com/careers/engineering",
        "https://acme.com/jobs/berlin",
        "https://acme.com/karriere/stellen",
    ]


def test_a_board_that_was_already_read_is_not_followed_again() -> None:
    """A board that was already read is not followed again."""
    html = links(("https://jobs.lever.co/acme", "Our jobs"))

    assert html_listing("https://acme.com/", html, {("lever", "acme")}).follow == []


def test_the_page_itself_is_not_followed() -> None:
    """The page itself is not followed."""
    html = links(("/careers", "Careers"))

    assert html_listing("https://acme.com/careers", html, set()).follow == []


# ---- choosing the entry --------------------------------------------------------------------


def test_the_entry_with_the_same_title_is_picked_and_the_hits_counted() -> None:
    """The entry with the same title is picked and the hits counted."""
    entries = [Entry("Designer", "", "u/1"), Entry("Python Developer", "", "u/2")]

    assert pick(JOB, entries) == (entries[1], 1)


def test_among_several_hits_the_one_in_the_jobs_city_wins() -> None:
    """Among several hits the one in the jobs city wins."""
    entries = [
        Entry("Python Developer", "Berlin", "u/1"),
        Entry("Python Developer (m/w/d)", "Hamburg, Germany", "u/2"),
    ]

    assert pick(JOB, entries) == (entries[1], 2)


def test_without_a_city_match_the_first_hit_is_taken() -> None:
    """Without a city match the first hit is taken."""
    entries = [Entry("Python Developer", "Berlin", "u/1"), Entry("Python Developer", "", "u/2")]

    assert pick(JOB, entries)[0] == entries[0]


def test_no_entry_with_that_title_gives_nothing() -> None:
    """No entry with that title gives nothing."""
    assert pick(JOB, [Entry("Cook", "", "u/1")]) == (None, 0)
    assert pick(JOB, []) == (None, 0)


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
    fetcher = Fetcher(client, Robots(client, pause=0), pause=0)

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


def test_the_fetcher_waits_after_each_request() -> None:
    """The fetcher waits after each request."""
    waits: list[float] = []
    server = Server({"https://acme.com/c": "x"})
    client = httpx.Client(transport=httpx.MockTransport(server))
    fetcher = Fetcher(client, Robots(client, pause=0), pause=1.5, sleep=waits.append)

    fetcher.get("acme", "https://acme.com/c")

    assert waits == [1.5]


# ---- one company ---------------------------------------------------------------------------

LEVER = "https://api.lever.co/v0/postings/acme?mode=json"


def lever_list(*titles: str) -> str:
    """A made-up Lever job list; each job's page is https://jobs.lever.co/acme/<n>."""
    return json.dumps(
        [
            {
                "text": t,
                "categories": {"location": "Hamburg"},
                "hostedUrl": f"https://jobs.lever.co/acme/{n}",
            }
            for n, t in enumerate(titles)
        ]
    )


def test_a_job_on_a_known_board_is_found_through_its_feed_and_its_page_verified() -> None:
    """A job on a known board is found through its feed and its page verified."""
    fetcher, server = fetcher_for(
        {LEVER: lever_list("Cook", "Python Developer"), "https://jobs.lever.co/acme/1": job_page()}
    )

    [row] = search_company(fetcher, "acme", Start("https://jobs.lever.co/acme/9", "board"), [JOB])

    assert row["outcome"] == FOUND
    assert row["route"] == "lever feed"
    assert row["found_url"] == "https://jobs.lever.co/acme/1"
    assert (row["entries"], row["title_hits"], row["city_ok"]) == (2, 1, True)
    assert real_asks(server) == [LEVER, "https://jobs.lever.co/acme/1"]


def test_a_smartrecruiters_board_is_read_as_a_page_and_its_api_is_never_asked() -> None:
    """A smartrecruiters board is read as a page and its api is never asked."""
    board = "https://jobs.smartrecruiters.com/AcmeAT"
    fetcher, server = fetcher_for(
        {board: '<a href="https://jobs.smartrecruiters.com/AcmeAT/9-x">Cook</a>'}
    )

    [row] = search_company(fetcher, "acme", Start(board, "board"), [JOB])

    assert row["route"] == "page links"
    assert not [url for url in server.asked if "api.smartrecruiters.com" in url]


def test_a_job_that_is_not_on_the_board_is_not_listed() -> None:
    """A job that is not on the board is not listed."""
    fetcher, _ = fetcher_for({LEVER: lever_list("Cook")})

    [row] = search_company(fetcher, "acme", Start("https://jobs.lever.co/acme", "board"), [JOB])

    assert row["outcome"] == NOT_LISTED
    assert (row["entries"], row["title_hits"], row["found_url"]) == (1, 0, "")


def test_a_match_whose_page_is_the_wrong_job_is_not_counted_as_found() -> None:
    """A match whose page is the wrong job is not counted as found."""
    fetcher, _ = fetcher_for(
        {
            LEVER: lever_list("Python Developer"),
            "https://jobs.lever.co/acme/0": job_page(title="Cook", company="Other Co"),
        }
    )

    [row] = search_company(fetcher, "acme", Start("https://jobs.lever.co/acme", "board"), [JOB])

    assert row["outcome"] == NOT_VERIFIED
    # The company still matches, because the board's own name is in the page's address.
    assert row["page_verdict"] == "opens, only part matches"
    assert row["found_url"] == "https://jobs.lever.co/acme/0"


def test_a_match_whose_page_is_dead_says_why() -> None:
    """A match whose page is dead says why."""
    fetcher, _ = fetcher_for({LEVER: lever_list("Python Developer")})

    [row] = search_company(fetcher, "acme", Start("https://jobs.lever.co/acme", "board"), [JOB])

    assert (row["outcome"], row["page_verdict"]) == (NOT_VERIFIED, "HTTP 404")


def test_a_company_page_that_links_to_a_board_leads_to_the_job_on_it() -> None:
    """A company page that links to a board leads to the job on it."""
    fetcher, server = fetcher_for(
        {
            "https://acme.com/careers": links(("https://jobs.lever.co/acme", "Open roles")),
            LEVER: lever_list("Python Developer"),
            "https://jobs.lever.co/acme/0": job_page(),
        }
    )

    [row] = search_company(
        fetcher, "acme", Start("https://acme.com/careers", "own careers page"), [JOB]
    )

    assert row["outcome"] == FOUND
    assert row["route"] == "page links > lever feed"
    assert real_asks(server) == ["https://acme.com/careers", LEVER, "https://jobs.lever.co/acme/0"]


def test_a_job_link_on_the_careers_page_itself_needs_no_second_level() -> None:
    """A job link on the careers page itself needs no second level."""
    fetcher, server = fetcher_for(
        {
            "https://acme.com/careers": links(("/jobs/7", "Python Developer (m/w/d)")),
            "https://acme.com/jobs/7": job_page(),
        }
    )

    [row] = search_company(
        fetcher, "acme", Start("https://acme.com/careers", "own careers page"), [JOB]
    )

    assert row["outcome"] == FOUND
    assert row["route"] == "page links"
    assert real_asks(server) == ["https://acme.com/careers", "https://acme.com/jobs/7"]


def test_a_job_on_a_list_page_one_level_down_is_found() -> None:
    """A job on a list page one level down is found."""
    fetcher, _ = fetcher_for(
        {
            "https://acme.com/careers": links(("/careers/engineering", "Engineering")),
            "https://acme.com/careers/engineering": links(("/jobs/7", "Python Developer")),
            "https://acme.com/jobs/7": job_page(),
        }
    )

    [row] = search_company(
        fetcher, "acme", Start("https://acme.com/careers", "own careers page"), [JOB]
    )

    assert row["outcome"] == FOUND
    assert row["route"] == "page links > page links"


def test_the_search_goes_no_deeper_than_two_levels() -> None:
    """The search goes no deeper than two levels."""
    fetcher, server = fetcher_for(
        {
            "https://acme.com/careers": links(("/careers/a", "A")),
            "https://acme.com/careers/a": links(("/careers/b", "B")),
            "https://acme.com/careers/b": links(("/jobs/7", "Python Developer")),
        }
    )

    [row] = search_company(
        fetcher, "acme", Start("https://acme.com/careers", "own careers page"), [JOB]
    )

    assert row["outcome"] == NOT_LISTED
    assert "https://acme.com/careers/b" not in server.asked


def test_the_second_level_is_only_read_for_jobs_still_missing() -> None:
    """The second level is only read for jobs still missing."""
    fetcher, server = fetcher_for(
        {
            "https://acme.com/careers": links(
                ("/jobs/7", "Python Developer"), ("/careers/more", "More jobs")
            ),
            "https://acme.com/jobs/7": job_page(),
        }
    )

    search_company(fetcher, "acme", Start("https://acme.com/careers", "own careers page"), [JOB])

    assert "https://acme.com/careers/more" not in server.asked


def test_two_jobs_of_one_company_share_the_pages_read() -> None:
    """Two jobs of one company share the pages read."""
    other = Job("2", "arbeitnow", "Data Engineer", "Acme GmbH", "Hamburg")
    fetcher, server = fetcher_for(
        {
            LEVER: lever_list("Python Developer", "Data Engineer"),
            "https://jobs.lever.co/acme/0": job_page(),
            "https://jobs.lever.co/acme/1": job_page(title="Data Engineer"),
        }
    )

    rows = search_company(
        fetcher, "acme", Start("https://jobs.lever.co/acme", "board"), [JOB, other]
    )

    assert [row["outcome"] for row in rows] == [FOUND, FOUND]
    assert real_asks(server).count(LEVER) == 1


def test_a_page_that_needs_javascript_is_unreadable_with_the_reason() -> None:
    """A page that needs javascript is unreadable with the reason."""
    fetcher, _ = fetcher_for({"https://acme.com/careers": "<html><body>Loading...</body></html>"})

    [row] = search_company(
        fetcher, "acme", Start("https://acme.com/careers", "own careers page"), [JOB]
    )

    assert row["outcome"] == UNREADABLE
    assert "probably JavaScript" in row["note"]


def test_a_board_that_does_not_answer_is_unreadable_with_the_reason() -> None:
    """A board that does not answer is unreadable with the reason."""
    fetcher, _ = fetcher_for({LEVER: (404, "nope")})

    [row] = search_company(fetcher, "acme", Start("https://jobs.lever.co/acme", "board"), [JOB])

    assert row["outcome"] == UNREADABLE
    assert "HTTP 404" in row["note"]


def test_a_feed_in_the_wrong_shape_is_unreadable_not_a_crash() -> None:
    """A feed in the wrong shape is unreadable not a crash."""
    fetcher, _ = fetcher_for({LEVER: '{"oops": 1}'})

    [row] = search_company(fetcher, "acme", Start("https://jobs.lever.co/acme", "board"), [JOB])

    assert row["outcome"] == UNREADABLE


def test_when_the_cap_runs_out_the_job_is_not_found_and_the_reason_is_the_cap() -> None:
    """When the cap runs out the job is not found and the reason is the cap."""
    fetcher, _ = fetcher_for({LEVER: lever_list("Python Developer")}, cap=1)

    [row] = search_company(fetcher, "acme", Start("https://jobs.lever.co/acme", "board"), [JOB])

    assert (row["outcome"], row["page_verdict"]) == (NOT_VERIFIED, "request cap reached")


def test_a_company_with_no_careers_page_from_the_search_has_nothing_to_read() -> None:
    """A company with no careers page from the search has nothing to read."""
    fetcher, server = fetcher_for({})

    [row] = search_company(fetcher, "acme", None, [JOB])

    assert row["outcome"] == NO_START
    assert server.asked == []


def test_the_crawl_reads_one_board_only_once() -> None:
    """The crawl reads one board only once."""
    fetcher, server = fetcher_for({LEVER: lever_list("Cook")})
    crawl = Crawl(fetcher, "acme", Start("https://jobs.lever.co/acme", "board"))

    crawl.widen()
    crawl._read("https://jobs.lever.co/acme/42")

    assert real_asks(server) == [LEVER]


# ---- which jobs and which start ------------------------------------------------------------


def result(kind: str, url: str) -> dict[str, str]:
    """One line of the careers search's table."""
    return {"kind": kind, "url": url}


def test_the_start_is_a_board_before_an_own_page_before_a_site() -> None:
    """The start is a board before an own page before a site."""
    results = [
        result("other", "https://glassdoor.de/x"),
        result("own site", "https://acme.com"),
        result("own careers page", "https://acme.com/careers"),
        result("board", "https://jobs.lever.co/acme"),
    ]

    assert pick_start(results) == Start("https://jobs.lever.co/acme", "board")
    assert pick_start(results[:3]) == Start("https://acme.com/careers", "own careers page")
    assert pick_start(results[:2]) == Start("https://acme.com", "own site")


def test_with_only_other_results_there_is_no_start() -> None:
    """With only other results there is no start."""
    assert pick_start([result("other", "https://glassdoor.de/x"), result("ats other", "u")]) is None
    assert pick_start([]) is None


def write_rows(path: Path, rows: list[tuple[str, str, str, str]]) -> Path:
    """Write a made-up table of jobs: id, title, company, city."""
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["linkedin_job_id", "title", "company", "city"])
        writer.writerows(rows)
    return path


def test_only_the_jobs_that_were_not_verified_are_looked_for(tmp_path: Path) -> None:
    """Only the jobs that were not verified are looked for."""
    arbeitnow = write_rows(
        tmp_path / "arbeitnow_rows.csv", [("a1", "T1", "C1", "X"), ("a2", "T2", "C2", "Y")]
    )
    linkedin = write_rows(tmp_path / "linkedin_rows.csv", [("a1", "T3", "C3", "Z")])

    jobs = unsolved_jobs([arbeitnow, linkedin], {("arbeitnow", "a1")})

    # The same id from the other source is a different job.
    assert [(j.origin, j.id, j.title) for j in jobs] == [
        ("arbeitnow", "a2", "T2"),
        ("linkedin", "a1", "T3"),
    ]


def test_a_job_keeps_the_board_address_of_its_rows_and_an_old_file_has_none(
    tmp_path: Path,
) -> None:
    """A job keeps the board address of its rows and an old file has none."""
    new = tmp_path / "arbeitnow_rows.csv"
    new.write_text(
        "linkedin_job_id,title,company,city,board_url\n"
        "a1,T1,C1,X, https://www.arbeitnow.com/jobs/companies/c1/t1 \n"
        "a2,T2,C2,Y,\n",
        encoding="utf-8",
    )
    old = write_rows(tmp_path / "linkedin_rows.csv", [("l1", "T3", "C3", "Z")])

    jobs = unsolved_jobs([new, old], set())

    assert [j.board_url for j in jobs] == ["https://www.arbeitnow.com/jobs/companies/c1/t1", "", ""]


def test_the_search_table_is_read_by_company_in_rank_order(tmp_path: Path) -> None:
    """The search table is read by company in rank order."""
    path = tmp_path / "careers_results.csv"
    path.write_text(
        "company_no,rank,kind,domain,title,url,site_key\n"
        "2,2,other,d,t,u2,k\n2,1,board,d,t,u1,k\n1,1,own site,d,t,u0,k\n",
        encoding="utf-8",
    )

    read = read_search_results(path)

    assert [row["url"] for row in read[2]] == ["u1", "u2"]
    assert [row["url"] for row in read[1]] == ["u0"]


# ---- the summary ---------------------------------------------------------------------------


def test_the_summary_counts_outcomes_and_the_new_total() -> None:
    """The summary counts outcomes and the new total."""
    fetcher, _ = fetcher_for(
        {LEVER: lever_list("Python Developer"), "https://jobs.lever.co/acme/0": job_page()}
    )
    rows = search_company(fetcher, "acme", Start("https://jobs.lever.co/acme", "board"), [JOB])
    rows += search_company(fetcher, "x", None, [Job("2", "linkedin", "T", "X", "Y")])

    text = summary(rows, verified_before=65, total_jobs=139)

    assert "jobs not verified before: 2" in text
    assert f"1  {FOUND}" in text
    assert f"1  {NO_START}" in text
    assert "lever feed" in text
    assert "verified jobs: 65 of 139 before, 66 of 139 with this step" in text


def test_the_source_of_a_job_is_the_name_of_its_rows_file(tmp_path: Path) -> None:
    """The source of a job is the name of its rows file."""
    himalayas = write_rows(tmp_path / "himalayas_rows.csv", [("hi1", "T1", "C1", "Remote")])
    other = write_rows(tmp_path / "alerts.csv", [("x1", "T2", "C2", "Wien")])

    jobs = unsolved_jobs([himalayas, other], set())

    assert [(j.origin, j.id) for j in jobs] == [("himalayas", "hi1"), ("linkedin", "x1")]


# ---- the job's own record as a second chance ------------------------------------------------

GH_BOARD = Start("https://job-boards.greenhouse.io/acme", "board")
GH_FEED = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
GH_JOB_PAGE = "https://careers.example/job?gh_jid=77"
GH_RECORD = "https://boards-api.greenhouse.io/v1/boards/acme/jobs/77"
WK_BOARD = Start("https://apply.workable.com/acme", "board")
WK_FEED = "https://apply.workable.com/api/v1/widget/accounts/acme"
WK_JOB_PAGE = "https://apply.workable.com/j/AB12"
WK_RECORD = "https://apply.workable.com/api/v2/accounts/acme/jobs/AB12"
JAVASCRIPT_PAGE = "<html><body><div id='root'></div></body></html>"


def gh_feed(job_id: object = 77) -> str:
    """A made-up Greenhouse job list with the one job."""
    job = {"id": job_id, "title": "Python Developer", "absolute_url": GH_JOB_PAGE}
    return json.dumps({"jobs": [job | {"location": {"name": "Hamburg"}}]})


def gh_record(company: str = "Acme", title: str = "Python Developer") -> str:
    """A made-up Greenhouse job record."""
    return json.dumps(
        {"title": title, "company_name": company, "location": {"name": "Hamburg"}, "content": "x"}
    )


def wk_feed(shortcode: object = "AB12") -> str:
    """A made-up Workable job list with the one job."""
    job = {"title": "Python Developer", "city": "Hamburg", "url": WK_JOB_PAGE}
    return json.dumps({"jobs": [job | {"shortcode": shortcode}]})


def wk_record(
    state: str = "published", text: str = "<p>Acme builds logistics software.</p>"
) -> str:
    """A made-up Workable job record."""
    return json.dumps(
        {"title": "Python Developer", "state": state, "location": {"city": "Hamburg"},
         "description": text, "requirements": ""}
    )  # fmt: skip


def run_greenhouse(pages: dict[str, Any], cap: int = 6) -> tuple[dict, Server]:
    """Search the made-up Greenhouse board for JOB. Returns the row and the fake internet."""
    fetcher, server = fetcher_for({GH_FEED: gh_feed()} | pages, cap=cap)
    [row] = search_company(fetcher, "acme", GH_BOARD, [JOB])
    return row, server


def test_a_page_drawn_by_javascript_is_verified_by_the_record() -> None:
    """A page drawn by JavaScript is verified by the record."""
    row, _ = run_greenhouse({GH_JOB_PAGE: JAVASCRIPT_PAGE, GH_RECORD: gh_record()})

    assert row["outcome"] == FOUND
    assert row["found_url"] == GH_JOB_PAGE  # the company's page is still the link
    assert row["page_verdict"].startswith("VERIFIED")
    assert row["note"].startswith(RECORD_NOTE)
    assert "nothing readable" in row["note"]  # what the page said is kept
    assert row["apply_methods"] == ""  # a record says nothing about how to apply


def test_a_page_that_only_part_matches_is_verified_by_the_record() -> None:
    """A page that only part matches is verified by the record."""
    page = job_page(company="Someone Else")  # right job, but the company is not named
    row, _ = run_greenhouse({GH_JOB_PAGE: page, GH_RECORD: gh_record()})

    assert (row["outcome"], row["note"].startswith(RECORD_NOTE)) == (FOUND, True)


def test_a_page_that_did_not_open_is_verified_by_the_record() -> None:
    """A page that did not open is verified by the record."""
    row, _ = run_greenhouse({GH_JOB_PAGE: (403, "no"), GH_RECORD: gh_record()})

    assert (row["outcome"], "HTTP 403" in row["note"]) == (FOUND, True)


def test_a_page_that_verifies_is_enough_and_the_record_is_not_asked() -> None:
    """A page that verifies is enough and the record is not asked."""
    row, server = run_greenhouse({GH_JOB_PAGE: job_page(), GH_RECORD: gh_record()})

    assert (row["outcome"], row["note"]) == (FOUND, "")
    assert GH_RECORD not in server.asked


def test_a_record_of_another_company_does_not_rescue_the_page() -> None:
    """A record of another company does not rescue the page."""
    row, _ = run_greenhouse({GH_JOB_PAGE: JAVASCRIPT_PAGE, GH_RECORD: gh_record("Other Co")})

    assert (row["outcome"], row["note"]) == (NOT_VERIFIED, "")
    assert "nothing readable" in row["page_verdict"]


def test_a_closed_job_has_no_record_so_the_page_verdict_stands() -> None:
    """A closed job has no record so the page verdict stands."""
    row, server = run_greenhouse({GH_JOB_PAGE: JAVASCRIPT_PAGE})  # the record answers 404

    assert row["outcome"] == NOT_VERIFIED
    assert GH_RECORD in server.asked


def test_the_record_counts_against_the_companys_request_cap() -> None:
    """The record counts against the company's request cap."""
    row, server = run_greenhouse(
        {GH_JOB_PAGE: JAVASCRIPT_PAGE, GH_RECORD: gh_record()}, cap=2
    )  # the list and the page use both

    assert row["outcome"] == NOT_VERIFIED
    assert GH_RECORD not in server.asked


def test_a_system_without_records_does_not_ask_for_one() -> None:
    """A system without records does not ask for one."""
    feed = json.dumps([{"text": "Python Developer", "hostedUrl": "https://jobs.lever.co/acme/1"}])
    fetcher, server = fetcher_for({LEVER: feed, "https://jobs.lever.co/acme/1": JAVASCRIPT_PAGE})

    [row] = search_company(fetcher, "acme", Start("https://jobs.lever.co/acme", "board"), [JOB])

    assert row["outcome"] == NOT_VERIFIED
    assert len(real_asks(server)) == 2  # the list and the page, nothing more


def test_a_workable_job_is_verified_by_its_record_when_the_text_names_the_company() -> None:
    """A Workable job is verified by its record when the text names the company."""
    pages = {WK_FEED: wk_feed(), WK_JOB_PAGE: JAVASCRIPT_PAGE, WK_RECORD: wk_record()}
    fetcher, _ = fetcher_for(pages)

    [row] = search_company(fetcher, "acme", WK_BOARD, [JOB])

    assert (row["outcome"], row["found_url"]) == (FOUND, WK_JOB_PAGE)


def test_a_workable_job_that_is_no_longer_published_is_not_verified() -> None:
    """A Workable job that is no longer published is not verified."""
    pages = {WK_FEED: wk_feed(), WK_JOB_PAGE: JAVASCRIPT_PAGE, WK_RECORD: wk_record("closed")}
    fetcher, _ = fetcher_for(pages)

    [row] = search_company(fetcher, "acme", WK_BOARD, [JOB])

    assert row["outcome"] == NOT_VERIFIED


def test_a_record_that_robots_txt_disallows_is_not_asked() -> None:
    """A record that robots.txt disallows is not asked."""
    robots = "User-agent: *\nDisallow: /"
    row, server = run_greenhouse(
        {
            GH_JOB_PAGE: JAVASCRIPT_PAGE,
            GH_RECORD: gh_record(),
            "https://boards-api.greenhouse.io/robots.txt": robots,
        }
    )

    assert row["outcome"] == NOT_VERIFIED
    assert GH_RECORD not in server.asked


# ---- JOIN boards are shown a few jobs at a time --------------------------------------------

JOIN_BOARD = "https://join.com/companies/acme"


def join_page(number: int, count: int, *jobs: tuple[str, str]) -> str:
    """A made-up JOIN company page: its jobs as (title, path under the company) and its paging."""
    paging = (
        f'{{"pagination":{{"page":{number},"pageCount":{count},"pageSize":5,"total":{count * 5}}}}}'
    )
    body = "".join(f'<a href="/companies/acme/{path}">{title}</a>' for title, path in jobs)
    return f"<html><body>{body}<script>var state = {paging};</script></body></html>"


def test_the_first_page_of_a_join_board_leads_to_the_others() -> None:
    """The first page of a JOIN board leads to the others."""
    listing = html_listing(JOIN_BOARD, join_page(1, 3, ("Cook", "1-cook")), set())

    assert listing.follow == [f"{JOIN_BOARD}?page=2", f"{JOIN_BOARD}?page=3"]
    assert listing.note == ""


def test_a_join_board_with_one_page_or_a_later_page_leads_nowhere() -> None:
    """A JOIN board with one page or a later page leads nowhere."""
    assert html_listing(JOIN_BOARD, join_page(1, 1), set()).follow == []
    assert html_listing(f"{JOIN_BOARD}?page=2", join_page(2, 3), set()).follow == []


def test_a_page_that_is_not_a_join_board_is_not_paged() -> None:
    """A page that is not a JOIN board is not paged."""
    elsewhere = html_listing("https://acme.example/careers", join_page(1, 3), set())

    assert elsewhere.follow == []


def test_a_join_board_without_paging_data_leads_nowhere() -> None:
    """A JOIN board without paging data leads nowhere."""
    assert html_listing(JOIN_BOARD, links(("/x", "x")), set()).follow == []


def test_a_big_join_board_is_cut_at_the_page_limit_and_says_so() -> None:
    """A big JOIN board is cut at the page limit and says so."""
    listing = html_listing(f"{JOIN_BOARD}?x=1", join_page(1, 40), set())

    assert listing.follow == [f"{JOIN_BOARD}?page={n}" for n in range(2, MAX_JOIN_PAGES + 1)]
    assert f"{MAX_JOIN_PAGES}" in listing.note
    assert "40" in listing.note


def test_a_job_on_the_third_page_of_a_join_board_is_found() -> None:
    """A job on the third page of a JOIN board is found."""
    job_path = "9-python-developer"
    pages = {
        JOIN_BOARD: join_page(1, 3, ("Cook", "1-cook")),
        f"{JOIN_BOARD}?page=2": join_page(2, 3, ("Baker", "2-baker")),
        f"{JOIN_BOARD}?page=3": join_page(3, 3, ("Python Developer", job_path)),
        f"{JOIN_BOARD}/{job_path}": job_page(),
    }
    fetcher, server = fetcher_for(pages)

    [row] = search_company(fetcher, "acme", Start(JOIN_BOARD, "board"), [JOB])

    assert (row["outcome"], row["found_url"]) == (FOUND, f"{JOIN_BOARD}/{job_path}")
    assert len(real_asks(server)) == 4  # three pages and the job's page


def test_each_page_of_a_join_board_is_read_once() -> None:
    """Each page of a JOIN board is read once."""
    pages = {
        JOIN_BOARD: join_page(1, 3, ("Cook", "1-cook")),
        f"{JOIN_BOARD}?page=2": join_page(2, 3, ("Baker", "2-baker")),
        f"{JOIN_BOARD}?page=3": join_page(3, 3, ("Chef", "3-chef")),
    }
    fetcher, server = fetcher_for(pages)

    [row] = search_company(fetcher, "acme", Start(JOIN_BOARD, "board"), [JOB])

    assert row["outcome"] == NOT_LISTED
    assert sorted(real_asks(server)) == sorted(pages)


def test_a_cut_join_board_says_so_in_the_notes_of_a_job_not_found() -> None:
    """A cut JOIN board says so in the notes of a job not found."""
    pages = {JOIN_BOARD: join_page(1, 40, ("Cook", "1-cook"))}
    fetcher, _ = fetcher_for(pages)

    [row] = search_company(fetcher, "acme", Start(JOIN_BOARD, "board"), [JOB])

    assert "40 pages" in row["note"]


# ---- SmartRecruiters pages -----------------------------------------------------------------

SR_START = Start("https://careers.smartrecruiters.com/acme", "board")


def test_a_smartrecruiters_company_sent_to_its_own_site_is_read_there() -> None:
    """A SmartRecruiters company sent to its own site is read there."""
    own = "https://jobs.acme.example/en"
    pages = {
        SR_START.url: (302, "", {"location": own}),
        own: links(("/en/job/1", "Python Developer")),
        "https://jobs.acme.example/en/job/1": job_page(),
    }
    fetcher, _ = fetcher_for(pages)

    [row] = search_company(fetcher, "acme", SR_START, [JOB])

    assert row["outcome"] == FOUND


def test_a_made_up_smartrecruiters_company_is_sent_to_the_front_page_and_read_as_no_board() -> None:
    """A made-up SmartRecruiters company is sent to the front page and read as no board."""
    front = "https://jobs.smartrecruiters.com/"
    pages = {
        SR_START.url: (302, "", {"location": front}),
        front: links(("/a", "Search jobs"), ("/b", "Python Developer")),
    }
    fetcher, _ = fetcher_for(pages)

    [row] = search_company(fetcher, "acme", SR_START, [JOB])

    assert (row["outcome"], row["entries"]) == (UNREADABLE, 0)
    assert "no such board" in row["note"]


def test_the_front_page_is_only_a_dead_end_for_smartrecruiters_not_for_another_site() -> None:
    """The front page is only a dead end for SmartRecruiters not for another site."""
    pages = {
        SR_START.url: (302, "", {"location": "https://careers.acme.example/"}),
        "https://careers.acme.example/": links(("/job/1", "Python Developer")),
        "https://careers.acme.example/job/1": job_page(),
    }
    fetcher, _ = fetcher_for(pages)

    [row] = search_company(fetcher, "acme", SR_START, [JOB])

    assert row["outcome"] == FOUND  # a company's own site root is a real page


def test_links_of_a_page_that_was_redirected_are_read_against_where_it_ended_up() -> None:
    """Links of a page that was redirected are read against where it ended up."""
    pages = {
        "https://acme.example/careers": (302, "", {"location": "https://jobs.acme.example/en"}),
        "https://jobs.acme.example/en": links(("/en/job/1", "Python Developer")),
        "https://jobs.acme.example/en/job/1": job_page(),
    }
    fetcher, _ = fetcher_for(pages)

    [row] = search_company(fetcher, "acme", Start("https://acme.example/careers", "careers"), [JOB])

    assert (row["outcome"], row["found_url"]) == (FOUND, "https://jobs.acme.example/en/job/1")
