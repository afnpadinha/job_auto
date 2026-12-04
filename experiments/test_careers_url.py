"""Tests for the careers_url rule, on made-up companies. No network.

Run with: uv run pytest experiments
"""

import pytest
from careers_url import careers_url_from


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
