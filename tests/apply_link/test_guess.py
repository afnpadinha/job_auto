"""Tests for guess.py: made-up company names and a fake internet. No network."""

import pytest
from fakes import (
    JOB,
    LEVER,
    fetcher_for,
    job_page,
    join_page,
    lever_list,
    links,
)

from job_scout.apply_link.boards import board_of
from job_scout.apply_link.careers import FOUND, NOT_LISTED, NOT_VERIFIED, Job
from job_scout.apply_link.guess import (
    NO_BOARD,
    STARTS,
    board_names,
    candidate_starts,
    guess_company,
)

# ---- the names a company might have ---------------------------------------------------------


@pytest.mark.parametrize(
    ("company", "expected"),
    [
        ("Auto1Group", ["auto1group"]),
        ("Roadsurfer GmbH", ["roadsurfer"]),
        ("SAP SE", ["sap"]),
        ("Trusted Shops SE (DE)", ["trustedshops", "trusted-shops", "trusted"]),
        ("Mistral.ai", ["mistral", "mistralai", "mistral-ai"]),
        ("Müller & Söhne AG", ["mullersohne", "muller-sohne", "muller"]),
        ("Foo Group", ["foo", "foogroup", "foo-group"]),
        (
            "The Exploration Company",
            [
                "explorationcompany", "exploration-company", "theexplorationcompany",
                "the-exploration-company", "exploration",
            ],
        ),
    ],
)  # fmt: skip
def test_a_company_name_becomes_the_names_its_board_might_have(
    company: str, expected: list[str]
) -> None:
    """A company name becomes the names its board might have."""
    assert board_names(company) == expected


@pytest.mark.parametrize("company", ["", "   ", "GmbH", "(DE)", "SE AG", "...", "日本語"])
def test_a_name_with_nothing_to_make_a_board_name_from_gives_none(company: str) -> None:
    """A name with nothing to make a board name from gives none."""
    assert board_names(company) == []


def test_a_very_long_name_is_not_tried() -> None:
    """A very long name is not tried."""
    assert board_names("a" * 80) == []


def test_the_first_word_alone_is_tried_only_when_it_is_long_enough_to_mean_something() -> None:
    """The first word alone is tried only when it is long enough to mean something."""
    assert "big" not in board_names("Big Data Partners")
    assert "partners" in board_names("Partners Data Company")


def test_every_name_is_one_the_board_reader_accepts() -> None:
    """Every name is one the board reader accepts."""
    for company in ["Mistral.ai", "The Exploration Company", "A&B Söhne GmbH", "x.io"]:
        for vendor, name, start in candidate_starts(company):
            board = board_of(start.url)
            assert board is not None, (vendor, name)
            assert (board.vendor, board.name) == (vendor, name)


# ---- what is tried, in which order ----------------------------------------------------------


def test_every_system_is_tried_for_a_name_before_the_next_name() -> None:
    """Every system is tried for a name before the next name."""
    tries = [(vendor, name) for vendor, name, _ in candidate_starts("Trusted Shops SE")]

    systems = [vendor for vendor, _ in STARTS]
    assert tries[: len(systems)] == [(vendor, "trustedshops") for vendor in systems]
    assert tries[len(systems) : 2 * len(systems)] == [
        (vendor, "trusted-shops") for vendor in systems
    ]


def test_join_and_smartrecruiters_are_tried_but_workday_is_not() -> None:
    """Join and smartrecruiters are tried but workday is not."""
    vendors = {vendor for vendor, _ in STARTS}

    assert {"join", "smartrecruiters"} <= vendors
    assert "workday" not in vendors


# ---- looking for a job on the guessed boards ------------------------------------------------

ACME_JOB = Job("1", "arbeitnow", "Python Developer (m/f/d)", "Acme", "Hamburg")
BOARD_PAGE = "https://jobs.lever.co/acme/0"


def test_the_first_board_that_lists_jobs_is_searched_and_the_job_found() -> None:
    """The first board that lists jobs is searched and the job found."""
    fetcher, server = fetcher_for({LEVER: lever_list("Python Developer"), BOARD_PAGE: job_page()})

    [row] = guess_company(fetcher, "acme", "Acme", [JOB])

    assert row["outcome"] == FOUND
    assert (row["guess"], row["found_url"]) == ("lever:acme", BOARD_PAGE)
    assert row["tried"] == 3  # greenhouse and ashby answered 404 first
    assert row["start_kind"] == "name guess"
    assert not [url for url in server.asked if "workable" in url or "recruitee" in url]


def test_no_board_under_any_name_says_so_for_every_job() -> None:
    """No board under any name says so for every job."""
    fetcher, _ = fetcher_for({})
    jobs = [ACME_JOB, Job("2", "linkedin", "Cook", "Acme", "Wien")]

    rows = guess_company(fetcher, "acme", "Acme", jobs)

    assert [(r["id"], r["origin"], r["outcome"], r["guess"], r["tried"]) for r in rows] == [
        ("1", "arbeitnow", NO_BOARD, "", len(STARTS)),
        ("2", "linkedin", NO_BOARD, "", len(STARTS)),
    ]


def test_a_company_with_no_usable_name_is_not_asked_anything() -> None:
    """A company with no usable name is not asked anything."""
    fetcher, server = fetcher_for({})

    [row] = guess_company(fetcher, "x", "GmbH", [ACME_JOB])

    assert (row["outcome"], row["tried"]) == (NO_BOARD, 0)
    assert server.asked == []


def test_a_board_that_lists_jobs_but_not_this_one_is_kept_and_no_other_is_tried() -> None:
    """A board that lists jobs but not this one is kept and no other is tried."""
    fetcher, server = fetcher_for({LEVER: lever_list("Cook")})

    [row] = guess_company(fetcher, "acme", "Acme", [JOB])

    assert (row["outcome"], row["guess"]) == (NOT_LISTED, "lever:acme")
    assert not [url for url in server.asked if "workable" in url]


def test_an_empty_board_is_not_a_board_so_the_next_guess_is_tried() -> None:
    """An empty board is not a board so the next guess is tried."""
    fetcher, _ = fetcher_for(
        {"https://boards-api.greenhouse.io/v1/boards/acme/jobs": '{"jobs": []}'}
    )

    [row] = guess_company(fetcher, "acme", "Acme", [JOB])

    assert row["outcome"] == NO_BOARD


def test_a_board_of_another_company_with_the_same_name_is_not_accepted() -> None:
    """A board of another company with the same name is not accepted."""
    other = job_page(title="Cook", company="Other Co")
    fetcher, _ = fetcher_for({LEVER: lever_list("Python Developer"), BOARD_PAGE: other})

    [row] = guess_company(fetcher, "acme", "Acme", [JOB])

    assert row["outcome"] == NOT_VERIFIED  # the page has to name this company and this job
    assert row["guess"] == "lever:acme"


def test_each_guess_has_its_own_request_cap() -> None:
    """Each guess has its own request cap."""
    fetcher, _ = fetcher_for({LEVER: lever_list("Python Developer"), BOARD_PAGE: job_page()}, cap=2)

    [row] = guess_company(fetcher, "acme", "Acme", [JOB])

    assert row["outcome"] == FOUND  # two 404s did not use up the board's list and its page


def test_all_of_a_companys_jobs_are_looked_for_on_the_one_board() -> None:
    """All of a company's jobs are looked for on the one board."""
    fetcher, server = fetcher_for(
        {LEVER: lever_list("Python Developer", "Cook"), BOARD_PAGE: job_page()}
    )
    cook = Job("2", "arbeitnow", "Cook", "Acme", "Hamburg")

    rows = guess_company(fetcher, "acme", "Acme", [JOB, cook])

    assert [r["guess"] for r in rows] == ["lever:acme", "lever:acme"]
    assert server.asked.count(LEVER) == 1  # the list is read once for both jobs


def test_a_join_board_is_found_under_the_company_name_and_its_later_pages_are_read() -> None:
    """A join board is found under the company name and its later pages are read."""
    board = "https://join.com/companies/acme"
    job = "https://join.com/companies/acme/55-python-developer"
    fetcher, server = fetcher_for(
        {
            board: join_page(1, 2, ("Cook", "1-cook")),
            f"{board}?page=2": join_page(2, 2, ("Python Developer", "55-python-developer")),
            job: job_page(),
        }
    )

    [row] = guess_company(fetcher, "acme", "Acme", [JOB])

    assert (row["outcome"], row["guess"], row["found_url"]) == (FOUND, "join:acme", job)
    assert f"{board}?page=2" in server.asked


def test_a_name_smartrecruiters_sends_to_its_front_page_is_not_a_board() -> None:
    """A name smartrecruiters sends to its front page is not a board."""
    front = "https://jobs.smartrecruiters.com/"
    fetcher, _ = fetcher_for(
        {
            "https://careers.smartrecruiters.com/acme": (302, "", {"location": front}),
            front: links(("/a", "Search jobs"), ("/b", "Sign in")),
        }
    )

    [row] = guess_company(fetcher, "acme", "Acme", [JOB])

    assert row["outcome"] == NO_BOARD  # a page with links is not a board
