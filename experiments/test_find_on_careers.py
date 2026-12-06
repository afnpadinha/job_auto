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
    NO_START,
    NOT_LISTED,
    NOT_VERIFIED,
    UNREADABLE,
    Board,
    Crawl,
    Entry,
    Fetcher,
    Job,
    Start,
    board_of,
    feed_url,
    html_listing,
    is_public,
    parse_feed,
    pick,
    pick_start,
    read_search_results,
    search_company,
    summary,
    unsolved_jobs,
)
from verify_pages import Robots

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


@pytest.mark.parametrize(
    ("url", "vendor", "name"),
    [
        ("https://boards.greenhouse.io/acme/jobs/1", "greenhouse", "acme"),
        ("https://job-boards.greenhouse.io/acme", "greenhouse", "acme"),
        ("https://jobs.lever.co/acme/abc-123", "lever", "acme"),
        ("https://jobs.ashbyhq.com/acme", "ashby", "acme"),
        ("https://you.ashbyhq.com/perk/uuid", "ashby", "perk"),
        ("https://jobs.smartrecruiters.com/AcmeAT/99-dev", "smartrecruiters", "AcmeAT"),
        ("https://apply.workable.com/acme/j/ABC/", "workable", "acme"),
        ("https://acme.recruitee.com/o/dev", "recruitee", "acme"),
        ("https://acme.jobs.personio.de/job/5", "personio", "acme"),
        ("https://acme.jobs.personio.com", "personio", "acme"),
        ("https://join.com/companies/acme", "join", "acme"),
    ],
)
def test_a_link_on_a_hiring_system_gives_its_board(url: str, vendor: str, name: str) -> None:
    """A link on a hiring system gives its board."""
    board = board_of(url)

    assert board is not None
    assert (board.vendor, board.name) == (vendor, name)


@pytest.mark.parametrize(
    "url",
    [
        "https://acme.com/careers",
        "https://www.recruitee.com/pricing",
        "https://join.com/companies/acme/123-job",  # one job, not the board
        "https://join.com/jobs",
        "https://boards.greenhouse.io/",
        "https://jobs.lever.co/ac%20me",
        "https://jobs.lever.co/acme.evil.com",
        "https://api.ashbyhq.com/posting-api/job-board/x",
        "https://a.b.jobs.personio.de/xml",
        "https://jobs.workable.com/view/x",
    ],
)
def test_other_links_and_unsafe_names_give_no_board(url: str) -> None:
    """Other links and unsafe names give no board."""
    assert board_of(url) is None


def test_every_board_but_join_has_a_feed_address_built_from_its_name() -> None:
    """Every board but join has a feed address built from its name."""
    assert feed_url(Board("recruitee", "acme", "acme.recruitee.com")) == (
        "https://acme.recruitee.com/api/offers/"
    )
    assert feed_url(Board("greenhouse", "acme", "boards.greenhouse.io")) == (
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
    )
    assert feed_url(Board("lever", "acme", "jobs.lever.co")) == (
        "https://api.lever.co/v0/postings/acme?mode=json"
    )
    assert feed_url(Board("ashby", "acme", "jobs.ashbyhq.com")) == (
        "https://api.ashbyhq.com/posting-api/job-board/acme"
    )
    assert feed_url(Board("workable", "acme", "apply.workable.com")) == (
        "https://apply.workable.com/api/v1/widget/accounts/acme"
    )
    assert feed_url(Board("personio", "acme", "acme.jobs.personio.de")) == (
        "https://acme.jobs.personio.de/xml"
    )
    assert "limit=100" in (feed_url(Board("smartrecruiters", "Acme", "x")) or "")
    assert feed_url(Board("join", "acme", "join.com")) is None


# ---- job lists -----------------------------------------------------------------------------


def listing_of(vendor: str, payload: Any, name: str = "acme") -> Any:
    """Parse a made-up answer as if `vendor` had sent it."""
    host = {"personio": "acme.jobs.personio.de"}.get(vendor, "x.example")
    return parse_feed(
        Board(vendor, name, host), payload if isinstance(payload, str) else json.dumps(payload)
    )


FEEDS = [
    ("recruitee", {"offers": [{"title": "Dev", "city": "Hamburg", "careers_url": "https://u/1"}]}),
    ("greenhouse", {"jobs": [{"title": "Dev", "location": {"name": "Hamburg"}, "absolute_url": "https://u/1"}]}),
    ("lever", [{"text": "Dev", "categories": {"location": "Hamburg"}, "hostedUrl": "https://u/1"}]),
    ("ashby", {"jobs": [{"title": "Dev", "location": "Hamburg", "jobUrl": "https://u/1"}]}),
    ("workable", {"jobs": [{"title": "Dev", "city": "Hamburg", "url": "https://u/1"}]}),
]  # fmt: skip


@pytest.mark.parametrize(("vendor", "payload"), FEEDS)
def test_each_feed_gives_title_place_and_link(vendor: str, payload: Any) -> None:
    """Each feed gives title place and link."""
    assert listing_of(vendor, payload).entries == [Entry("Dev", "Hamburg", "https://u/1")]


def test_smartrecruiters_builds_the_job_link_and_says_when_the_list_is_cut_short() -> None:
    """Smartrecruiters builds the job link and says when the list is cut short."""
    payload = {
        "totalFound": 250,
        "content": [{"id": "77", "name": "Dev", "location": {"city": "Wien"}}],
    }

    listing = listing_of("smartrecruiters", payload, name="AcmeAT")

    assert listing.entries == [Entry("Dev", "Wien", "https://jobs.smartrecruiters.com/AcmeAT/77")]
    assert listing.note == "only the first 1 of 250 jobs"


def test_personio_reads_the_xml_list() -> None:
    """Personio reads the xml list."""
    xml = (
        "<workzag-jobs><position><id>5</id><name>Dev</name><office>Berlin</office></position>"
        "<position><id></id><name>No id</name></position></workzag-jobs>"
    )

    assert listing_of("personio", xml).entries == [
        Entry("Dev", "Berlin", "https://acme.jobs.personio.de/job/5")
    ]


@pytest.mark.parametrize("vendor", [vendor for vendor, _ in FEEDS])
@pytest.mark.parametrize("payload", [{}, {"jobs": "x", "offers": 5, "content": None}, "text", 5])
def test_an_answer_in_the_wrong_shape_is_refused_not_a_crash(vendor: str, payload: Any) -> None:
    """An answer in the wrong shape is refused not a crash."""
    text = payload if isinstance(payload, str) else json.dumps(payload)

    with pytest.raises(ValueError):
        parse_feed(Board(vendor, "acme", "x.example"), text)


def test_a_personio_answer_that_is_not_the_job_list_is_refused() -> None:
    """A personio answer that is not the job list is refused."""
    for text in ("<html/>", "not xml at all"):
        with pytest.raises(ValueError):
            listing_of("personio", text)


def test_entries_without_a_title_or_a_link_are_dropped() -> None:
    """Entries without a title or a link are dropped."""
    payload = {"jobs": [{"title": "", "jobUrl": "https://u/1"}, {"title": "Dev"}, "x", None]}

    assert listing_of("ashby", payload).entries == []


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


def test_two_answers_of_429_stop_the_run() -> None:
    """Two answers of 429 stop the run."""
    fetcher, _ = fetcher_for({"https://acme.com/c": (429, "slow down")})

    first = fetcher.get("acme", "https://acme.com/c")
    assert not fetcher.stopped
    fetcher.get("acme", "https://acme.com/c")

    assert first.reason == "rate limited (429)"
    assert fetcher.stopped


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
