"""Tests for apply_link/careers.py, on made-up pages and a fake internet. No network."""

import json
from typing import Any

from fakes import (
    JOB,
    LEVER,
    Server,
    fetcher_for,
    job_page,
    join_page,
    lever_list,
    links,
    real_asks,
)

from job_scout.apply_link.boards import Entry
from job_scout.apply_link.careers import (
    FOUND,
    MAX_JOIN_PAGES,
    NO_START,
    NOT_LISTED,
    NOT_VERIFIED,
    UNREADABLE,
    Crawl,
    Job,
    Start,
    html_listing,
    pick,
    search_company,
)
from job_scout.apply_link.judge import RECORD_NOTE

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


# ---- one company ---------------------------------------------------------------------------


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
