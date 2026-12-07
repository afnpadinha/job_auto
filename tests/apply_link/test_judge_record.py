"""Tests for verify_record.py: made-up job records. No network."""

import json
from typing import Any

import pytest

from job_scout.apply_link.judge import judge_record

JOB = {"title": "Python Developer (m/f/d)", "company": "Acme GmbH", "city": "Hamburg"}
VERIFIED = "VERIFIED: right job, live"


def greenhouse(**changes: Any) -> str:
    """A made-up Greenhouse job record, with some fields changed."""
    record = {
        "title": "Python Developer",
        "company_name": "Acme",
        "location": {"name": "Hamburg, Germany"},
        "offices": [{"name": "Berlin Office"}],
        "content": "&lt;p&gt;Acme builds logistics software.&lt;/p&gt;",
    }
    return json.dumps(record | changes)


def workable(**changes: Any) -> str:
    """A made-up Workable job record, with some fields changed."""
    record = {
        "title": "Python Developer",
        "state": "published",
        "location": {"city": "Hamburg", "country": "Germany"},
        "description": "<p>Acme builds logistics software.</p>",
        "requirements": "<ul><li>Python</li></ul>",
    }
    return json.dumps(record | changes)


# ---- Greenhouse ---------------------------------------------------------------------------


def test_a_greenhouse_record_with_the_right_title_and_company_is_verified() -> None:
    """A Greenhouse record with the right title and company is verified."""
    facts = judge_record("greenhouse", greenhouse(), JOB)

    assert facts["verdict"] == VERIFIED
    assert (facts["title_ok"], facts["company_ok"], facts["city_ok"]) == (True, True, True)


def test_the_company_of_a_greenhouse_record_is_its_company_field_not_its_text() -> None:
    """The company of a Greenhouse record is its company field not its text."""
    text = greenhouse(company_name="Other Co", content="Acme is a competitor of ours")

    facts = judge_record("greenhouse", text, JOB)

    assert (facts["verdict"], facts["company_ok"]) == ("record: only part matches", False)


def test_a_greenhouse_record_of_another_title_and_company_is_not_this_job() -> None:
    """A Greenhouse record of another title and company is not this job."""
    text = greenhouse(title="Chef", company_name="Other Co")

    assert judge_record("greenhouse", text, JOB)["verdict"] == "record: not this job"


def test_the_right_company_with_another_title_is_a_part_match() -> None:
    """The right company with another title is a part match."""
    text = greenhouse(title="Chef")

    assert judge_record("greenhouse", text, JOB)["verdict"] == "record: only part matches"


def test_the_place_may_be_the_location_or_an_office_and_a_missing_place_is_not_a_miss() -> None:
    """The place may be the location or an office and a missing place is not a miss."""
    in_office = greenhouse(location={"name": "Remote"}, offices=[{"name": "Hamburg HQ"}])
    elsewhere = greenhouse(location={"name": "Remote"}, offices=[])
    job = JOB | {"city": ""}

    assert judge_record("greenhouse", in_office, JOB)["city_ok"] is True
    assert judge_record("greenhouse", elsewhere, JOB)["city_ok"] is False
    assert judge_record("greenhouse", elsewhere, job)["verdict"] == VERIFIED  # place not required


def test_odd_location_fields_do_not_break_a_greenhouse_record() -> None:
    """Odd location fields do not break a Greenhouse record."""
    text = greenhouse(location="Hamburg", offices=[None, {"name": 3}, {"name": "Hamburg"}])

    facts = judge_record("greenhouse", text, JOB)

    assert (facts["verdict"], facts["city_ok"]) == (VERIFIED, True)


# ---- Workable -----------------------------------------------------------------------------


def test_a_workable_record_is_verified_when_its_text_names_the_company() -> None:
    """A Workable record is verified when its text names the company."""
    facts = judge_record("workable", workable(), JOB)

    assert facts["verdict"] == VERIFIED
    assert (facts["live"], facts["city_ok"]) == (True, True)


def test_a_workable_record_that_is_not_published_is_closed() -> None:
    """A Workable record that is not published is closed."""
    for state in ("closed", "draft", "", None):
        assert judge_record("workable", workable(state=state), JOB)["verdict"] == (
            "closed or not found"
        )


def test_a_workable_text_that_does_not_name_the_company_is_a_part_match() -> None:
    """A Workable text that does not name the company is a part match."""
    text = workable(description="<p>We build logistics software.</p>")

    assert judge_record("workable", text, JOB)["verdict"] == "record: only part matches"


def test_the_company_may_be_named_in_the_requirements_or_the_benefits() -> None:
    """The company may be named in the requirements or the benefits."""
    text = workable(description="x", requirements="<p>Join Acme</p>")
    later = workable(description="x", benefits="<p>Acme pays well</p>")

    assert judge_record("workable", text, JOB)["verdict"] == VERIFIED
    assert judge_record("workable", later, JOB)["verdict"] == VERIFIED


def test_html_tags_around_the_company_do_not_hide_it() -> None:
    """Html tags around the company do not hide it."""
    text = workable(description="<p>Join <b>Acme</b> today</p>", requirements="")

    assert judge_record("workable", text, JOB)["verdict"] == VERIFIED


def test_a_company_name_inside_a_tag_is_not_text() -> None:
    """A company name inside a tag is not text."""
    text = workable(description='<p class="Acme">We build software</p>', requirements="")

    assert judge_record("workable", text, JOB)["verdict"] == "record: only part matches"


# ---- answers that are not a record --------------------------------------------------------


@pytest.mark.parametrize("text", ["", "not json", "[]", "null", "42", '"text"'])
def test_an_answer_that_is_not_a_record_is_unreadable(text: str) -> None:
    """An answer that is not a record is unreadable."""
    for vendor in ("greenhouse", "workable"):
        assert judge_record(vendor, text, JOB) == {"verdict": "record unreadable"}


def test_a_record_without_a_title_is_unreadable() -> None:
    """A record without a title is unreadable."""
    for vendor, record in (("greenhouse", greenhouse), ("workable", workable)):
        assert judge_record(vendor, record(title=None), JOB)["verdict"] == "record unreadable"


def test_a_system_that_has_no_reader_is_unreadable() -> None:
    """A system that has no reader is unreadable."""
    assert judge_record("lever", greenhouse(), JOB) == {"verdict": "record unreadable"}
