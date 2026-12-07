"""Tests for apply_link/links.py: what a link points to. Pure, no network."""

import pytest

from job_scout.apply_link.links import careers_url_from, domain_of, on_domain, site_key


@pytest.mark.parametrize(
    ("job_url", "expected"),
    [
        # Own site: the domain and the first folder (query and fragment dropped).
        (
            "https://careers.acme.example/job/Wien-Data-Engineer-%28m-f%29/123/?feedId=1",
            "https://careers.acme.example",
        ),
        (
            "https://jobs.acme.example/careers/job/563?utm_source=linkedin&d=acme.example#!s=4",
            "https://jobs.acme.example/careers",
        ),
        ("https://www.acme.example/en/jobs/12-data-engineer", "https://acme.example/en"),
        (
            "https://acme.example/Job/5",
            "https://acme.example",
        ),  # `job` is the posting, not a folder
        ("https://acme.example/careers/data-engineer-123", "https://acme.example/careers"),
        ("https://acme.example/", "https://acme.example"),
        # Recruiting platforms.
        ("https://join.com/companies/acme/123-data-engineer", "https://join.com/companies/acme"),
        ("https://acme.recruitee.com/o/data-engineer", "https://acme.recruitee.com"),
        ("https://boards.greenhouse.io/acme/jobs/123", "https://boards.greenhouse.io/acme"),
        (
            "https://job-boards.eu.greenhouse.io/acme/jobs/9",
            "https://job-boards.eu.greenhouse.io/acme",
        ),
        ("https://jobs.ashbyhq.com/acme/0a1b-2c3d", "https://jobs.ashbyhq.com/acme"),
        ("https://jobs.lever.co/acme/0a1b-2c3d", "https://jobs.lever.co/acme"),
        (
            "https://jobs.smartrecruiters.com/AcmeGmbH/1000-data-engineer",
            "https://jobs.smartrecruiters.com/AcmeGmbH",
        ),
        ("https://apply.workable.com/acme/j/ABC123/", "https://apply.workable.com/acme"),
        ("https://acme.jobs.personio.de/job/42?language=en", "https://acme.jobs.personio.de"),
    ],
)
def test_the_list_page_is_found_from_the_job_link(job_url: str, expected: str) -> None:
    """Each known layout gives the company's list page, without query or trailing slash."""
    assert careers_url_from(job_url) == expected


@pytest.mark.parametrize(
    "job_url",
    [
        "https://www.linkedin.com/jobs/view/123",  # a board, not the company
        "https://jobs.workable.com/view/ABC",  # Workable's own aggregator
        "https://jobs.workable.com/job/ABC",  # the own-site rule alone would accept this one
        "https://join.com/companies",  # too short to name a company
        "https://apply.workable.com/",  # no company in the path
        "ftp://acme.example/job/1",
        "not a link",
        "",
    ],
)
def test_no_list_page_when_it_cannot_be_told(job_url: str) -> None:
    """Boards, odd links and unknown layouts give None rather than a guess."""
    assert careers_url_from(job_url) is None


def test_a_folder_that_only_starts_with_job_is_kept() -> None:
    """`jobsearch` is a folder like any other; only `job` and `jobs` are the posting."""
    assert careers_url_from("https://acme.example/jobsearch/5") == "https://acme.example/jobsearch"


def test_a_lookalike_domain_is_not_a_platform() -> None:
    """`notjoin.com` is not `join.com`: it gets the own-site rule, not JOIN's two segments."""
    assert (
        careers_url_from("https://notjoin.com/companies/acme/1-job")
        == "https://notjoin.com/companies"
    )
    assert careers_url_from("https://notjoin.com/job/1") == "https://notjoin.com"


def test_domain_of_drops_www_and_port() -> None:
    """The host is compared without `www.` and without a port."""
    assert domain_of("https://www.example.com:8080/a?b=1") == "example.com"
    assert domain_of("not a url") == ""


def test_on_domain_matches_subdomains_but_not_lookalikes() -> None:
    """`jobs.lever.co` is on `lever.co`; `notlever.co` and `lever.co.evil.com` are not."""
    assert on_domain("jobs.lever.co", ["lever.co"])
    assert on_domain("lever.co", ["lever.co"])
    assert not on_domain("notlever.co", ["lever.co"])
    assert not on_domain("lever.co.evil.com", ["lever.co"])


# ---- what identifies a place on the web ------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://jobs.ashbyhq.com/acme/123-dev", "https://jobs.ashbyhq.com/acme"),
        ("https://jobs.ashbyhq.com/acme", "https://jobs.ashbyhq.com/acme"),
        ("https://jobs.lever.co/acme/abc-1", "https://jobs.lever.co/acme"),
        ("https://acme.recruitee.com/o/dev", "https://acme.recruitee.com"),
        ("https://www.acme.com/careers/dev", "acme.com"),
        ("https://careers.acme.com", "acme.com"),
        ("https://jobs.acme.co.uk/x", "acme.co.uk"),
    ],
)
def test_two_links_of_one_board_or_one_site_have_the_same_key(url: str, expected: str) -> None:
    """A board is told by its list page, a company's own site by its registered domain."""
    assert site_key(url) == expected


def test_a_hiring_system_page_with_no_company_in_it_has_no_key() -> None:
    """The cross-company site of Workable is not a company's board."""
    assert site_key("https://jobs.workable.com/view/abc") is None


def test_a_link_without_a_host_has_no_key() -> None:
    """Nothing to compare."""
    assert site_key("not a link") is None
