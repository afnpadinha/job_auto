"""Tests for apply_link/boards.py: made-up addresses and job lists. No network."""

import json
from typing import Any

import pytest

from job_scout.apply_link.boards import Board, Entry, board_of, feed_url, parse_feed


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
    # its robots.txt disallows the API for every crawler but LinkedIn's
    assert feed_url(Board("smartrecruiters", "Acme", "jobs.smartrecruiters.com")) is None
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
    expected = Entry("Dev", "Hamburg", "https://u/1", vendor=vendor)
    assert listing_of(vendor, payload).entries == [expected]


def test_a_vendor_without_a_job_list_reader_raises_instead_of_guessing() -> None:
    """A vendor without a job list reader raises instead of guessing."""
    with pytest.raises(ValueError, match="no job list reader"):
        listing_of("smartrecruiters", {"content": []})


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


# ---- the address of a job's own record ----------------------------------------------------

GREENHOUSE_LIST = {"jobs": [{"id": 77, "title": "Dev", "absolute_url": "https://u/1"}]}
WORKABLE_LIST = {"jobs": [{"shortcode": "AB12", "title": "Dev", "url": "https://u/1"}]}


def test_a_greenhouse_and_a_workable_entry_know_where_their_record_is() -> None:
    """A Greenhouse and a Workable entry know where their record is."""
    [gh] = listing_of("greenhouse", GREENHOUSE_LIST).entries
    [wk] = listing_of("workable", WORKABLE_LIST).entries

    assert (gh.record, gh.vendor) == (
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/77",
        "greenhouse",
    )
    assert (wk.record, wk.vendor) == (
        "https://apply.workable.com/api/v2/accounts/acme/jobs/AB12",
        "workable",
    )


@pytest.mark.parametrize("vendor", ["lever", "ashby", "recruitee"])
def test_the_other_hiring_systems_have_no_record_address(vendor: str) -> None:
    """The other hiring systems have no record address."""
    [entry] = listing_of(vendor, dict(FEEDS)[vendor]).entries

    assert entry.record == ""


@pytest.mark.parametrize("ident", [None, "", "../../x", "7 7", "a/b", "7?x=1"])
def test_an_entry_with_a_missing_or_unsafe_id_has_no_record_address(ident: object) -> None:
    """An entry with a missing or unsafe id has no record address."""
    greenhouse = {"jobs": [GREENHOUSE_LIST["jobs"][0] | {"id": ident}]}
    workable = {"jobs": [WORKABLE_LIST["jobs"][0] | {"shortcode": ident}]}

    [gh] = listing_of("greenhouse", greenhouse).entries
    [wk] = listing_of("workable", workable).entries

    assert (gh.record, wk.record) == ("", "")
