from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from job_scout.sources.errors import FetchError
from job_scout.sources.recruitee import board_url, fetch_board, parse_recruitee


def offer(**changes: Any) -> dict[str, Any]:
    """One made-up offer with the fields Recruitee really sends (names taken from a real board)."""
    base: dict[str, Any] = {
        "id": 1001,
        "guid": "abc12",
        "slug": "python-developer-1",
        "status": "published",
        "title": "Python Developer",
        "company_name": "Acme GmbH",
        "description": "<p>Build <b>APIs</b>.</p>",
        "requirements": "<ul><li>Python</li><li>SQL</li></ul>",
        "careers_url": "https://acme.recruitee.com/o/python-developer-1",
        "careers_apply_url": "https://acme.recruitee.com/o/python-developer-1/c/new",
        "city": "Hamburg",
        "location": "Homeoffice",
        "country_code": "DE",
        "remote": False,
        "hybrid": False,
        "on_site": True,
        "employment_type_code": "fulltime_permanent",
        "published_at": "2026-12-04 06:13:39 UTC",
        "min_hours": None,
        "max_hours": None,
    }
    return base | changes


def board(*offers: dict[str, Any]) -> dict[str, Any]:
    return {"offers": list(offers)}


# ---- parsing -------------------------------------------------------------------------------


def test_maps_the_basic_fields() -> None:
    result = parse_recruitee(board(offer()))

    assert result.failures == []
    [posting] = result.postings
    assert posting.company_name == "Acme GmbH"
    assert posting.title == "Python Developer"
    assert posting.location == "Hamburg"
    assert posting.work_mode == "onsite"
    assert posting.employment_type == "full_time"
    assert posting.posted_at == datetime(2026, 12, 4, 6, 13, 39, tzinfo=UTC)


def test_the_apply_form_is_the_link_and_the_jobs_page_is_the_fallback() -> None:
    with_apply, without_apply = parse_recruitee(
        board(offer(), offer(careers_apply_url=None))
    ).postings

    assert with_apply.url == "https://acme.recruitee.com/o/python-developer-1/c/new"
    assert without_apply.url == "https://acme.recruitee.com/o/python-developer-1"


def test_the_description_and_the_requirements_become_one_plain_text() -> None:
    [posting] = parse_recruitee(board(offer())).postings

    assert posting.description == "Build APIs.\n\n- Python\n- SQL"


def test_an_offer_without_requirements_keeps_its_description() -> None:
    [posting] = parse_recruitee(board(offer(requirements=None))).postings

    assert posting.description == "Build APIs."


def test_an_empty_requirements_field_adds_no_blank_lines() -> None:
    [posting] = parse_recruitee(board(offer(requirements="<p> </p>"))).postings

    assert posting.description == "Build APIs."


def test_the_raw_offer_is_kept_whole() -> None:
    raw = offer(some_new_field="x")

    [posting] = parse_recruitee(board(raw)).postings

    assert posting.raw == raw


def test_a_board_without_offers_gives_nothing() -> None:
    result = parse_recruitee(board())

    assert result.postings == []
    assert result.failures == []


@pytest.mark.parametrize("payload", [{}, {"offers": None}, {"offers": {}}, {"offers": "x"}])
def test_an_answer_without_an_offers_list_is_refused(payload: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="offers"):
        parse_recruitee(payload)


# ---- what the offer must have --------------------------------------------------------------


@pytest.mark.parametrize("missing", ["title", "company_name", "description"])
def test_an_offer_missing_a_required_field_is_a_failure_and_the_others_survive(
    missing: str,
) -> None:
    bad = offer(**{missing: None})

    result = parse_recruitee(board(offer(slug="ok-1"), bad, offer(slug="ok-2")))

    assert [p.raw["slug"] for p in result.postings] == ["ok-1", "ok-2"]
    [failure] = result.failures
    assert failure.raw == bad
    assert missing in failure.reason


@pytest.mark.parametrize("not_an_offer", ["text", 5, None, ["a"]])
def test_something_that_is_not_an_offer_is_a_failure_not_a_crash(not_an_offer: Any) -> None:
    result = parse_recruitee({"offers": [not_an_offer, offer()]})

    assert len(result.postings) == 1
    assert [f.raw for f in result.failures] == [not_an_offer]


def test_a_description_that_is_only_markup_is_a_failure() -> None:
    result = parse_recruitee(board(offer(description="<p></p>", requirements=None)))

    assert result.postings == []
    assert "description" in result.failures[0].reason


# ---- the fields that are read with care ----------------------------------------------------


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ({"remote": True, "hybrid": False, "on_site": False}, "remote"),
        ({"remote": False, "hybrid": True, "on_site": False}, "hybrid"),
        ({"remote": False, "hybrid": False, "on_site": True}, "onsite"),
        ({"remote": False, "hybrid": False, "on_site": False}, None),
        # Seen on a real board: the flags are not exclusive, so several are "unknown".
        ({"remote": True, "hybrid": True, "on_site": False}, None),
        ({"remote": True, "hybrid": False, "on_site": True}, None),
        ({"remote": True, "hybrid": True, "on_site": True}, None),
        ({"remote": "yes", "hybrid": 1, "on_site": None}, None),
    ],
)
def test_the_work_mode_is_only_set_when_exactly_one_flag_is(
    flags: dict[str, Any], expected: str | None
) -> None:
    [posting] = parse_recruitee(board(offer(**flags))).postings

    assert posting.work_mode == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("fulltime_permanent", "full_time"),  # the only code seen on a real board
        ("fulltime_fixed_term", "full_time"),
        ("parttime_permanent", "part_time"),
        ("internship", "internship"),
        ("freelance", "freelance"),
        ("volunteer", None),
        ("", None),
        (None, None),
        (5, None),
    ],
)
def test_the_employment_type_comes_from_the_kind_in_the_code(
    code: Any, expected: str | None
) -> None:
    [posting] = parse_recruitee(board(offer(employment_type_code=code))).postings

    assert posting.employment_type == expected


@pytest.mark.parametrize(
    "published_at",
    [None, "", "yesterday", 1764828819, "2026-13-45 00:00:00 UTC", "2026-12-04T06:13:39Z", True],
)
def test_a_bad_date_leaves_posted_at_empty_and_keeps_the_posting(published_at: Any) -> None:
    result = parse_recruitee(board(offer(published_at=published_at)))

    assert result.failures == []
    assert result.postings[0].posted_at is None


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, "Hamburg"),
        ({"city": None}, "Homeoffice"),  # the company's own label when there is no city
        ({"city": "  Berlin  "}, "Berlin"),
        ({"city": "", "location": " "}, None),
        ({"city": None, "location": None}, None),
        ({"city": 5, "location": ["x"]}, None),
    ],
)
def test_the_location_is_the_city_then_the_companys_own_label(
    changes: dict[str, Any], expected: str | None
) -> None:
    [posting] = parse_recruitee(board(offer(**changes))).postings

    assert posting.location == expected


# ---- the board name and the request --------------------------------------------------------


def test_board_url_builds_the_address_from_the_board_name() -> None:
    assert board_url("acme") == "https://acme.recruitee.com/api/offers/"
    assert board_url("acme-gmbh2") == "https://acme-gmbh2.recruitee.com/api/offers/"


@pytest.mark.parametrize(
    "name",
    ["", "Acme", "acme.evil.com", "acme/jobs", "acme@evil.com", "-acme", "acme com", "acme\n", "é"],
)
def test_a_board_name_that_is_not_a_plain_sub_domain_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="board name"):
        board_url(name)


def client_returning(body: Any, status: int = 200) -> tuple[httpx.Client, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_fetch_board_makes_one_request_to_the_boards_address() -> None:
    client, seen = client_returning(board(offer()))

    payload = fetch_board(client, "acme")

    assert [str(request.url) for request in seen] == ["https://acme.recruitee.com/api/offers/"]
    assert payload == board(offer())


def test_fetch_board_never_sends_a_request_for_a_bad_board_name() -> None:
    client, seen = client_returning(board())

    with pytest.raises(ValueError, match="board name"):
        fetch_board(client, "acme.evil.com")

    assert seen == []


@pytest.mark.parametrize("body", [[], {}, {"offers": None}, {"offers": {}}, "text"])
def test_fetch_board_rejects_an_answer_without_an_offers_list(body: Any) -> None:
    client, _ = client_returning(body)

    with pytest.raises(FetchError) as caught:
        fetch_board(client, "acme")

    assert caught.value.error_type == "bad_response"


def test_fetch_board_reports_a_board_that_does_not_exist() -> None:
    client, _ = client_returning({"error": "not found"}, status=404)

    with pytest.raises(FetchError) as caught:
        fetch_board(client, "nobody")

    assert caught.value.error_type == "http_error"


def test_fetch_board_reports_being_blocked() -> None:
    client, _ = client_returning({}, status=429)

    with pytest.raises(FetchError) as caught:
        fetch_board(client, "acme")

    assert caught.value.error_type == "blocked"
