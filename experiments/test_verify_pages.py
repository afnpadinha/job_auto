"""Tests for verify_pages.py, on made-up pages and a fake HTTP server. No network.

Run with: uv run pytest experiments
"""

import csv
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from verify_pages import (
    Robots,
    SiteLimits,
    candidates,
    check,
    company_named,
    host_of,
    job_postings,
    judge,
    norm,
    summary,
    vendor_of,
)

NOW = datetime(2026, 12, 6, tzinfo=UTC)
JOB = {"title": "Python Developer (m/f/d)", "company": "Acme GmbH", "city": "Hamburg"}
FILLER = "We build software for logistics. " * 20


def page(
    title: str = "Python Developer - Acme",
    heading: str = "Python Developer",
    body: str = "",
    head: str = "",
) -> str:
    """A made-up job page; the pieces can be changed to break one check."""
    return (
        f"<html><head><title>{title}</title>{head}</head><body><h1>{heading}</h1>"
        f"<p>{FILLER} Hamburg. {body}</p></body></html>"
    )


def ld(**fields: Any) -> str:
    """A JSON-LD block holding one JobPosting with the given fields."""
    import json

    posting = {"@type": "JobPosting", "title": "Python Developer"} | fields
    return f'<script type="application/ld+json">{json.dumps(posting)}</script>'


# ---- judging a page --------------------------------------------------------------------------


def test_a_page_with_the_title_company_and_city_is_verified() -> None:
    """A page with the title company and city is verified."""
    html = page(body='<a href="/o/1/apply">Apply now</a>')

    result = judge(JOB, html, "https://acme.test/jobs/1", NOW)

    assert result["verdict"] == "VERIFIED: right job, live"
    assert (result["title_ok"], result["company_ok"], result["city_ok"]) == (True, True, True)
    assert result["apply"] == "link"
    assert result["closed"] is False


def test_the_legal_form_of_the_company_and_the_tags_of_the_title_are_ignored() -> None:
    # The job says "Acme GmbH" and "(m/f/d)", the page says neither.
    """The legal form of the company and the tags of the title are ignored."""
    result = judge(JOB, page(), "https://x.test/1", NOW)

    assert result["title_ok"] is True
    assert result["company_ok"] is True


def test_the_company_can_be_named_only_by_the_address() -> None:
    """The company can be named only by the address."""
    html = page(title="Python Developer", body="")

    result = judge(JOB, html, "https://acme.recruitee.com/o/python-developer", NOW)

    assert result["company_ok"] is True


def test_another_job_at_another_company_is_not_this_job() -> None:
    """Another job at another company is not this job."""
    html = page(title="Data Engineer - Beta", heading="Data Engineer")

    result = judge(JOB, html, "https://beta.test/jobs/9", NOW)

    assert result["verdict"] == "opens, but not this job"


@pytest.mark.parametrize(
    ("title", "heading", "address"),
    [
        ("Python Developer - Beta", "Python Developer", "https://beta.test/1"),  # title only
        ("Data Engineer - Acme", "Data Engineer", "https://acme.test/1"),  # company only
    ],
)
def test_a_page_that_matches_only_in_part_says_so(title: str, heading: str, address: str) -> None:
    """A page that matches only in part says so."""
    result = judge(JOB, page(title=title, heading=heading), address, NOW)

    assert result["verdict"] == "opens, only part matches"


def test_a_page_with_almost_no_text_and_no_structured_data_is_unreadable() -> None:
    """A page with almost no text and no structured data is unreadable."""
    html = "<html><head><title>Acme</title></head><body><div id='app'></div></body></html>"

    result = judge(JOB, html, "https://acme.test/jobs/1", NOW)

    assert result["verdict"] == "opens, nothing readable (probably JavaScript)"


def test_structured_data_makes_a_nearly_empty_page_readable() -> None:
    """Structured data makes a nearly empty page readable."""
    html = "<html><head>" + ld(hiringOrganization={"name": "Acme"}) + "</head><body></body></html>"

    result = judge(JOB, html, "https://acme.test/jobs/1", NOW)

    assert result["readable"] is True
    assert result["verdict"] == "VERIFIED: right job, live"


@pytest.mark.parametrize(
    "phrase", ["This job is closed.", "Diese Stelle ist nicht mehr verfügbar", "Page not found"]
)
def test_a_page_that_says_the_vacancy_is_gone_is_closed(phrase: str) -> None:
    """A page that says the vacancy is gone is closed."""
    result = judge(JOB, page(body=phrase), "https://acme.test/jobs/1", NOW)

    assert result["verdict"] == "closed or not found"


@pytest.mark.parametrize(
    ("valid_through", "closed"),
    [
        ("2026-12-01T00:00:00Z", True),
        ("2026-12-01T00:00:00", True),  # no time zone: read as UTC
        ("2026-12-01", True),
        ("2027-01-31T00:00:00Z", False),
        ("not a date", False),
        (None, False),
    ],
)
def test_the_end_date_in_the_structured_data_closes_a_vacancy(
    valid_through: str | None, closed: bool
) -> None:
    """The end date in the structured data closes a vacancy."""
    html = page(head=ld(validThrough=valid_through))

    assert judge(JOB, html, "https://acme.test/1", NOW)["closed"] is closed


def test_the_structured_description_counts_only_when_it_is_long_enough() -> None:
    """The structured description counts only when it is long enough."""
    long_text, short_text = "x" * 300, "x" * 20

    assert judge(JOB, page(head=ld(description=long_text)), "https://a.test/1", NOW)["ld_desc"]
    assert not judge(JOB, page(head=ld(description=short_text)), "https://a.test/1", NOW)["ld_desc"]


# ---- the apply link --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('<a href="/x">Apply now</a>', "link"),
        ('<a href="/x">Jetzt bewerben</a>', "link"),
        ('<a href="https://acme.recruitee.com/o/1/c/new">Go</a>', "link"),
        ("<form action='/apply'><input type='file' name='cv'></form>", "form"),
        ("<form action='/search'><input name='q'></form>", "none"),  # no upload: not an application
        ("<p>nothing to click</p>", "none"),
        ('<a href="/about">About us</a>', "none"),
    ],
)
def test_the_apply_link_is_read_from_the_links_and_forms_of_the_page(
    body: str, expected: str
) -> None:
    """The apply link is read from the links and forms of the page."""
    assert judge(JOB, page(body=body), "https://acme.test/1", NOW)["apply"] == expected


def methods_of(body: str, head: str = "") -> str:
    """The ways to apply that the judge finds on a made-up page."""
    return judge(JOB, page(body=body, head=head), "https://acme.test/1", NOW)["apply_methods"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('<a href="mailto:bewerbung@acme.de">Mail us</a>', "email"),
        ('<a href="mailto:jobs@acme.de">Write</a>', "email"),
        ('<a href="mailto:x@acme.de?subject=Application">Write</a>', "email"),
        ('<a href="mailto:x@acme.de">Bewerbung per Mail</a>', "email"),
        ('<a href="mailto:info@acme.de">Contact</a>', "none"),
        ("<p>Bewerbungen bitte an karriere@acme.de</p>", "email"),
        ("<p>Please send your application to anna@acme.de</p>", "email"),
        ("<p>Questions? Write to anna@acme.de</p>", "none"),
        ("<p>Apply here. " + "word " * 60 + "Contact anna@acme.de</p>", "none"),  # too far apart
        ('<a href="/x">Apply now</a><a href="mailto:jobs@acme.de">Mail</a>', "link+email"),
        (
            '<a href="/x">Apply</a><form><input type="file"></form>'
            '<a href="mailto:hr@acme.de">m</a>',
            "link+form+email",
        ),
        ("<form><textarea name='message'></textarea></form>", "none"),
        ("<input type='file'>", "none"),  # an upload outside any form
    ],
)
def test_the_ways_to_apply_are_link_form_and_email_and_a_page_can_offer_several(
    body: str, expected: str
) -> None:
    """The ways to apply are link form and email and a page can offer several."""
    assert methods_of(body) == expected


def test_the_first_way_to_apply_is_the_main_one() -> None:
    """The first way to apply is the main one."""
    body = '<a href="mailto:jobs@acme.de">m</a><form><input type="file"></form>'

    facts = judge(JOB, page(body=body), "https://acme.test/1", NOW)

    assert (facts["apply"], facts["apply_methods"]) == ("form", "form+email")


def test_a_job_posting_that_says_direct_apply_counts_as_a_form() -> None:
    """A job posting that says direct apply counts as a form."""
    head = ld(directApply=True)

    assert methods_of("", head=head) == "form"


def test_any_form_tag_is_still_reported_apart_from_the_application_form() -> None:
    """Any form tag is still reported apart from the application form."""
    facts = judge(JOB, page(body="<form><input name='q'></form>"), "https://acme.test/1", NOW)

    assert (facts["form_tag"], facts["apply"]) == (True, "none")


# ---- the structured data ---------------------------------------------------------------------


def test_job_postings_are_found_however_they_are_nested() -> None:
    """Job postings are found however they are nested."""
    blocks = [
        '{"@type": "JobPosting", "title": "A"}',
        '{"@graph": [{"@type": "Organization"}, {"@type": "JobPosting", "title": "B"}]}',
        '[{"@type": ["Thing", "JobPosting"], "title": "C"}]',
        "{not json",
        '{"@type": "Organization"}',
    ]

    assert [p["title"] for p in job_postings(blocks)] == ["A", "B", "C"]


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


def test_norm_keeps_letters_and_digits_only() -> None:
    """Norm keeps letters and digits only."""
    assert norm("  Zürich: Dev/Ops (m/w/d)! ") == "zurich dev ops m w d"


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

    row = check(client, Robots(client, pause=0), candidate(), skip_join=False)

    assert row["verdict"] == "skipped: robots.txt disallows"
    assert seen == ["https://acme.test/robots.txt"]  # the page itself was not requested


def test_a_site_without_robots_txt_is_allowed() -> None:
    """A site without robots txt is allowed."""
    client = client_for({JOB_PAGE: httpx.Response(200, text=page())})

    row = check(client, Robots(client, pause=0), candidate(), skip_join=False)

    assert row["verdict"] == "VERIFIED: right job, live"
    assert row["status"] == 200


def test_a_robots_txt_that_cannot_be_read_skips_the_page() -> None:
    """A robots txt that cannot be read skips the page."""
    seen: list[str] = []
    client = client_for({"https://acme.test/robots.txt": httpx.Response(503)}, seen)

    row = check(client, Robots(client, pause=0), candidate(), skip_join=False)

    assert row["verdict"] == "skipped: robots.txt unreadable"
    assert JOB_PAGE not in seen


def test_robots_txt_is_read_once_per_site() -> None:
    """Robots txt is read once per site."""
    seen: list[str] = []
    client = client_for({}, seen)
    robots = Robots(client, pause=0)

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

    row = check(client, Robots(client, pause=0), candidate(), skip_join=False)

    assert row["verdict"] == verdict


def test_join_pages_can_be_left_out_and_nothing_is_requested() -> None:
    """Join pages can be left out and nothing is requested."""
    seen: list[str] = []
    client = client_for({}, seen)

    row = check(
        client,
        Robots(client, pause=0),
        candidate("https://join.com/companies/acme/1-dev"),
        skip_join=True,
    )

    assert row["verdict"] == "skipped: JOIN left out"
    assert seen == []


def test_join_pages_are_opened_by_default() -> None:
    """Join pages are opened by default."""
    url = "https://join.com/companies/acme/1-dev"
    client = client_for({url: httpx.Response(200, text=page())})

    row = check(client, Robots(client, pause=0), candidate(url), skip_join=False)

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

    row = check(client, Robots(client, pause=0), candidate(), skip_join=False)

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


# ---- the company's name in a text ----------------------------------------------------------


@pytest.mark.parametrize(
    ("company", "text", "expected"),
    [
        ("Acme GmbH", "we are acme and we build", True),  # the legal form is not needed
        ("Acme GmbH", "we build things", False),
        ("Trusted Shops", "trustedshops is hiring", True),  # spaces do not matter
        ("Auto 1", "auto1 group", True),
        ("GmbH", "gmbh", True),  # only a legal form: the whole name is used
        ("", "anything", False),
        ("   ", "anything", False),
    ],
)
def test_the_company_named_in_a_text(company: str, text: str, expected: bool) -> None:
    """The company named in a text."""
    assert company_named(company, text) is expected
