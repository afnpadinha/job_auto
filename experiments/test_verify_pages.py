"""Tests for verify_pages.py, on made-up pages and a fake HTTP server. No network.

Run with: uv run pytest experiments
"""

import csv
from pathlib import Path

import httpx
import pytest
from verify_pages import (
    candidates,
    check,
    summary,
    vendor_of,
)

from job_scout.apply_link.web import HostPacer, Robots

JOB = {"title": "Python Developer (m/f/d)", "company": "Acme GmbH", "city": "Hamburg"}


def page() -> str:
    """A made-up job page that the judge calls VERIFIED for JOB."""
    body = "We build software for logistics. " * 20
    return (
        "<html><head><title>Python Developer - Acme</title></head><body><h1>Python Developer</h1>"
        f"<p>{body} Hamburg. Acme.</p></body></html>"
    )


# ---- small helpers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://join.com/companies/acme/123-dev", "join"),
        ("https://acme.recruitee.com/o/x", "recruitee"),
        ("https://jobs.ashbyhq.com/acme/1", "ashby"),
        ("https://job-boards.greenhouse.io/acme/jobs/1", "greenhouse"),
        ("https://www.acme.com/careers/python", "own domain"),
    ],
)
def test_the_hiring_system_is_named_from_the_address(url: str, expected: str) -> None:
    """The hiring system is named from the address."""
    assert vendor_of(url) == expected


# ---- opening pages (a fake server) -----------------------------------------------------------


def client_for(routes: dict[str, httpx.Response], seen: list[str] | None = None) -> httpx.Client:
    """An HTTP client served by a fake site: the given answers, 404 for the rest."""

    def handler(request: httpx.Request) -> httpx.Response:
        """Answer a request from the fake site, noting its address."""
        if seen is not None:
            seen.append(str(request.url))
        return routes.get(str(request.url), httpx.Response(404, text="nope"))

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


JOB_PAGE = "https://acme.test/jobs/1"


def candidate(url: str = JOB_PAGE) -> dict[str, str]:
    """A job and the page the earlier search found for it."""
    return JOB | {"id": "j1", "origin": "arbeitnow", "url": url}


def test_a_site_that_disallows_the_page_is_never_asked_for_it() -> None:
    """A site that disallows the page is never asked for it."""
    seen: list[str] = []
    robots_txt = httpx.Response(200, text="User-agent: *\nDisallow: /jobs/")
    client = client_for({"https://acme.test/robots.txt": robots_txt}, seen)

    row = check(client, Robots(client, HostPacer(0)), candidate(), skip_join=False)

    assert row["verdict"] == "skipped: robots.txt disallows"
    assert seen == ["https://acme.test/robots.txt"]  # the page itself was not requested


def test_a_site_without_robots_txt_is_allowed() -> None:
    """A site without robots txt is allowed."""
    client = client_for({JOB_PAGE: httpx.Response(200, text=page())})

    row = check(client, Robots(client, HostPacer(0)), candidate(), skip_join=False)

    assert row["verdict"] == "VERIFIED: right job, live"
    assert row["status"] == 200


def test_a_robots_txt_that_cannot_be_read_skips_the_page() -> None:
    """A robots txt that cannot be read skips the page."""
    seen: list[str] = []
    client = client_for({"https://acme.test/robots.txt": httpx.Response(503)}, seen)

    row = check(client, Robots(client, HostPacer(0)), candidate(), skip_join=False)

    assert row["verdict"] == "skipped: robots.txt unreadable"
    assert JOB_PAGE not in seen


def test_robots_txt_is_read_once_per_site() -> None:
    """Robots txt is read once per site."""
    seen: list[str] = []
    client = client_for({}, seen)
    robots = Robots(client, HostPacer(0))

    robots.allows("https://acme.test/jobs/1")
    robots.allows("https://acme.test/jobs/2")
    robots.allows("https://other.test/jobs/1")

    assert seen == ["https://acme.test/robots.txt", "https://other.test/robots.txt"]


@pytest.mark.parametrize(
    ("status", "verdict"),
    [
        (404, "dead: HTTP 404"),
        (403, "dead: HTTP 403"),
        (500, "dead: HTTP 500"),
        (429, "rate limited"),
    ],
)
def test_a_page_that_does_not_answer_well_is_reported_with_its_status(
    status: int, verdict: str
) -> None:
    """A page that does not answer well is reported with its status."""
    client = client_for({JOB_PAGE: httpx.Response(status)})

    row = check(client, Robots(client, HostPacer(0)), candidate(), skip_join=False)

    assert row["verdict"] == verdict


def test_join_pages_can_be_left_out_and_nothing_is_requested() -> None:
    """Join pages can be left out and nothing is requested."""
    seen: list[str] = []
    client = client_for({}, seen)

    row = check(
        client,
        Robots(client, HostPacer(0)),
        candidate("https://join.com/companies/acme/1-dev"),
        skip_join=True,
    )

    assert row["verdict"] == "skipped: JOIN left out"
    assert seen == []


def test_join_pages_are_opened_by_default() -> None:
    """Join pages are opened by default."""
    url = "https://join.com/companies/acme/1-dev"
    client = client_for({url: httpx.Response(200, text=page())})

    row = check(client, Robots(client, HostPacer(0)), candidate(url), skip_join=False)

    assert row["vendor"] == "join"
    assert row["verdict"] == "VERIFIED: right job, live"


def test_a_network_error_is_reported_not_raised() -> None:
    """A network error is reported not raised."""

    def broken(request: httpx.Request) -> httpx.Response:
        """A site whose pages time out."""
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        raise httpx.ConnectTimeout("slow")

    client = httpx.Client(transport=httpx.MockTransport(broken))

    row = check(client, Robots(client, HostPacer(0)), candidate(), skip_join=False)

    assert row["verdict"] == "error: ConnectTimeout"


# ---- choosing the candidate pages ------------------------------------------------------------


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    """Write rows to a CSV file, with the first row's keys as the header."""
    with open(path, "w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def result(job: str, rank: int, tag: str, title_match: str, url: str) -> dict[str, str]:
    """One row of a search results file."""
    return {
        "linkedin_job_id": job,
        "search": "A",
        "rank": str(rank),
        "tag": tag,
        "title_match": title_match,
        "domain": "x",
        "title": "t",
        "url": url,
    }


def test_the_best_employer_looking_result_of_each_job_is_the_candidate(tmp_path: Path) -> None:
    """The best employer looking result of each job is the candidate."""
    rows = [
        {"linkedin_job_id": "j1", "title": "Dev", "company": "Acme", "city": "Berlin"},
        {"linkedin_job_id": "j2", "title": "Dev", "company": "Beta", "city": "Bonn"},
    ]
    results = [
        result("j1", 1, "other", "yes", "https://aggregator.test/1"),  # not employer-looking
        result("j1", 2, "ATS", "no", "https://ats.test/wrong"),  # title does not match
        result("j1", 3, "ATS", "yes", "https://ats.test/right"),
        result("j1", 4, "NAME", "yes", "https://acme.test/later"),  # a worse rank
        result("j2", 1, "other", "yes", "https://aggregator.test/2"),  # nothing usable for j2
    ]
    for name in ("arbeitnow", "linkedin"):
        write_csv(tmp_path / f"{name}_rows.csv", rows)
        write_csv(tmp_path / f"{name}_results.csv", results)

    found = candidates(out_dir=tmp_path, rows_dir=tmp_path)

    assert [(c["origin"], c["id"], c["url"]) for c in found] == [
        ("arbeitnow", "j1", "https://ats.test/right"),
        ("linkedin", "j1", "https://ats.test/right"),
    ]
    assert found[0]["company"] == "Acme"
    assert found[0]["city"] == "Berlin"


def test_candidates_read_the_sources_they_are_given_from_their_own_files(tmp_path: Path) -> None:
    """Candidates read the sources they are given from their own files."""
    rows = [{"linkedin_job_id": "h1", "title": "Dev", "company": "Acme", "city": "Remote"}]
    results = [result("h1", 1, "ATS", "yes", "https://ats.test/h1")]
    write_csv(tmp_path / "himalayas_rows.csv", rows)
    write_csv(tmp_path / "himalayas_results.csv", results)

    found = candidates(out_dir=tmp_path, rows_dir=tmp_path, origins=["himalayas"])

    assert [(c["origin"], c["id"], c["url"]) for c in found] == [
        ("himalayas", "h1", "https://ats.test/h1")
    ]


# ---- the report ------------------------------------------------------------------------------


def test_the_summary_counts_opened_skipped_and_verified_pages() -> None:
    """The summary counts opened skipped and verified pages."""
    good = {
        "verdict": "VERIFIED: right job, live",
        "origin": "arbeitnow",
        "vendor": "ashby",
        "jsonld": True,
        "ld_desc": True,
        "city_ok": True,
        "apply": "link",
        "apply_methods": "link+email",
        "form_tag": True,
    }
    rows = [
        good,
        good | {"origin": "linkedin"},
        {"verdict": "opens, but not this job", "origin": "linkedin", "vendor": "ashby"},
        {"verdict": "skipped: JOIN left out", "origin": "arbeitnow", "vendor": "join"},
    ]

    text = summary(rows)

    assert "jobs with a candidate page: 4 | opened: 3" in text
    assert "1 skipped: JOIN left out" in text
    assert "among the 2 verified" in text
    assert "link 2, application form 0, email 2, none 0" in text
    assert "any form tag, the old and looser measure: 2" in text
    assert "linkedin" in text
