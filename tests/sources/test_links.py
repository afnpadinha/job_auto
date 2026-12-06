"""clean_link: one job, one link, whatever tracking parameters came with it."""

import pytest

from job_scout.sources.links import clean_link
from job_scout.sources.models import JobPosting


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        # tracking parameters go
        ("https://x.test/jobs/1?utm_source=a&utm_medium=b", "https://x.test/jobs/1"),
        ("https://x.test/jobs/1?UTM_Campaign=a", "https://x.test/jobs/1"),
        (
            "https://jobs.lever.co/acme/1?lever-source=Twitter&lever-origin=applied",
            "https://jobs.lever.co/acme/1",
        ),
        ("https://x.test/jobs/1?gh_src=abc123", "https://x.test/jobs/1"),
        (
            "https://x.test/jobs/1?fbclid=1&gclid=2&msclkid=3&mc_cid=4&mc_eid=5",
            "https://x.test/jobs/1",
        ),
        (
            "https://x.test/jobs/1?trk=public_jobs&trkid=9&ref_src=tw&jobPipeline=x",
            "https://x.test/jobs/1",
        ),
        # the others stay, in their order and spelling
        ("https://x.test/job?id=7&utm_source=a&lang=de", "https://x.test/job?id=7&lang=de"),
        ("https://x.test/job?gh_jid=77&gh_src=z", "https://x.test/job?gh_jid=77"),
        ("https://x.test/job?ashby_jid=0aa7-1&utm_source=a", "https://x.test/job?ashby_jid=0aa7-1"),
        ("https://x.test/job?q=a%20b&utm_source=a", "https://x.test/job?q=a%20b"),
        # names that may carry a job reference are not touched
        ("https://x.test/job?ref=123", "https://x.test/job?ref=123"),
        ("https://x.test/job?source=7&src=8", "https://x.test/job?source=7&src=8"),
        # shape
        ("HTTPS://X.Test/Jobs/Python-Dev", "https://x.test/Jobs/Python-Dev"),
        ("https://x.test:443/jobs/1", "https://x.test/jobs/1"),
        ("http://x.test:80/jobs/1", "http://x.test/jobs/1"),
        ("https://x.test:8443/jobs/1", "https://x.test:8443/jobs/1"),
        ("https://x.test/jobs/1/", "https://x.test/jobs/1"),
        ("https://x.test/", "https://x.test/"),
        ("https://x.test", "https://x.test"),
        ("https://x.test/jobs/1#apply", "https://x.test/jobs/1"),
        ("https://x.test/#/jobs/7", "https://x.test/#/jobs/7"),
        ("  https://x.test/jobs/1  ", "https://x.test/jobs/1"),
        ("https://u:p@X.test/a/", "https://u:p@x.test/a"),
        ("https://x.test/jobs/1?&&utm_source=a&", "https://x.test/jobs/1"),
    ],
)
def test_the_link_is_cleaned(given: str, expected: str) -> None:
    assert clean_link(given) == expected


@pytest.mark.parametrize("blank", [None, "", "   ", "\n"])
def test_no_link_stays_no_link(blank: str | None) -> None:
    assert clean_link(blank) is None


@pytest.mark.parametrize(
    "text", ["not a link", "/Relative/Path", "mailto:A@B.test", "FTP://X.test/A/", "Some Text"]
)
def test_something_that_is_not_an_http_address_is_only_trimmed(text: str) -> None:
    assert clean_link(f" {text} ") == text


@pytest.mark.parametrize(
    "link", ["https://x.test/jobs/1", "https://x.test/job?id=7&lang=de", "https://x.test/#/jobs/7"]
)
def test_cleaning_twice_changes_nothing(link: str) -> None:
    assert clean_link(clean_link(link)) == clean_link(link)


def test_two_links_of_the_same_job_become_one() -> None:
    first = clean_link("https://x.test/jobs/1?utm_source=linkedin")
    second = clean_link("https://X.test/jobs/1/?utm_source=indeed#top")

    assert first == second == "https://x.test/jobs/1"


def test_two_different_jobs_stay_two() -> None:
    assert clean_link("https://x.test/job?id=1") != clean_link("https://x.test/job?id=2")


def test_a_posting_gets_its_link_cleaned_and_keeps_the_original_in_raw() -> None:
    raw = {"url": "https://x.test/jobs/1?utm_source=a"}

    posting = JobPosting(
        company_name="Acme", title="Dev", description="Build.", url=raw["url"], raw=raw
    )

    assert posting.url == "https://x.test/jobs/1"
    assert posting.raw["url"] == "https://x.test/jobs/1?utm_source=a"


def test_a_posting_with_a_blank_link_has_none() -> None:
    posting = JobPosting(company_name="Acme", title="Dev", description="Build.", url="  ", raw={})

    assert posting.url is None
