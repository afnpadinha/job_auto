"""Tests for apply_link/judge.py: made-up pages. No network."""

from datetime import UTC, datetime
from typing import Any

import pytest

from job_scout.apply_link.judge import company_named, job_postings, judge, norm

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


def test_norm_keeps_letters_and_digits_only() -> None:
    """Norm keeps letters and digits only."""
    assert norm("  Zürich: Dev/Ops (m/w/d)! ") == "zurich dev ops m w d"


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
