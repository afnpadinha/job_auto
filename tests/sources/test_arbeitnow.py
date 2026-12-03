import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from job_scout.sources.arbeitnow import fetch_page, parse_arbeitnow
from job_scout.sources.errors import FetchError

SAMPLE_FILE = Path(__file__).parent.parent / "fixtures" / "arbeitnow_sample.json"
API_URL = "https://board.test/api/jobs"


@pytest.fixture
def payload() -> dict[str, Any]:
    return json.loads(SAMPLE_FILE.read_text())


def test_parses_every_posting_in_the_sample(payload: dict[str, Any]) -> None:
    result = parse_arbeitnow(payload)
    assert len(result.postings) == len(payload["data"])
    assert result.failures == []


def test_maps_the_basic_fields(payload: dict[str, Any]) -> None:
    first = parse_arbeitnow(payload).postings[0]
    item = payload["data"][0]
    assert first.company_name == item["company_name"]
    assert first.title == item["title"]
    assert first.url == item["url"]
    assert first.location == "Bad Homburg"
    assert first.posted_at == datetime.fromtimestamp(item["created_at"], tz=UTC)


@pytest.mark.parametrize(
    "created_at",
    [10**30, -(10**30), 253402300800, 10**13, True, False, 1.5, "2024-01-01", None],
    ids=[
        "huge",
        "hugely negative",
        "first second of year 10000",
        "milliseconds",
        "true",
        "false",
        "float",
        "text",
        "null",
    ],
)
def test_an_unusable_created_at_gives_no_date_but_keeps_the_posting(
    payload: dict[str, Any], created_at: Any
) -> None:
    payload["data"][0]["created_at"] = created_at

    result = parse_arbeitnow(payload)

    assert result.failures == []
    assert result.postings[0].posted_at is None
    assert len(result.postings) == len(payload["data"])  # the rest of the page is untouched


def test_the_postings_after_one_with_a_bad_date_still_have_theirs(payload: dict[str, Any]) -> None:
    payload["data"][0]["created_at"] = 10**30

    postings = parse_arbeitnow(payload).postings

    assert postings[1].posted_at == datetime.fromtimestamp(payload["data"][1]["created_at"], tz=UTC)


def test_description_is_plain_text_with_line_breaks_and_punctuation(
    payload: dict[str, Any],
) -> None:
    first = parse_arbeitnow(payload).postings[0]
    assert first.description.startswith("Deine Aufgaben\n\nDu begeisterst dich für die")
    assert "," in first.description
    assert "." in first.description


def test_no_description_contains_html_tags(payload: dict[str, Any]) -> None:
    for posting in parse_arbeitnow(payload).postings:
        assert "<" not in posting.description


def test_keeps_the_original_payload_with_its_html(payload: dict[str, Any]) -> None:
    first = parse_arbeitnow(payload).postings[0]
    assert first.raw == payload["data"][0]
    assert first.raw["description"].startswith("<h2>Deine Aufgaben</h2>")


def test_remote_true_becomes_remote_and_false_stays_unknown(payload: dict[str, Any]) -> None:
    postings = parse_arbeitnow(payload).postings
    remote = [p for p, item in zip(postings, payload["data"], strict=True) if item["remote"]]
    not_remote = [
        p for p, item in zip(postings, payload["data"], strict=True) if not item["remote"]
    ]
    assert remote
    assert {p.work_mode for p in remote} == {"remote"}
    assert {p.work_mode for p in not_remote} == {None}


def test_empty_location_becomes_none(payload: dict[str, Any]) -> None:
    postings = parse_arbeitnow(payload).postings
    empty = [p for p, item in zip(postings, payload["data"], strict=True) if not item["location"]]
    assert empty
    assert {p.location for p in empty} == {None}


@pytest.mark.parametrize(
    ("job_types", "expected"),
    [
        (["Full Time"], "full_time"),
        (["Part Time"], "part_time"),
        (["Praktikum", "internship", "hilfstätigkeit / student"], "internship"),
        (["Werkstudent"], "working_student"),
        (["Freelancer"], "freelance"),
        (["Unbefristeter arbeitsvertrag", "berufserfahren"], None),  # contract and seniority only
        (["Full Time", "Part Time"], None),  # labels disagree
        ([], None),
    ],
)
def test_employment_type_from_job_types(
    payload: dict[str, Any], job_types: list[str], expected: str | None
) -> None:
    payload["data"] = [{**payload["data"][0], "job_types": job_types}]
    assert parse_arbeitnow(payload).postings[0].employment_type == expected


@pytest.mark.parametrize("missing", ["title", "company_name", "description"])
def test_a_posting_without_a_required_field_is_a_failure_with_a_reason(
    payload: dict[str, Any], missing: str
) -> None:
    broken = copy.deepcopy(payload["data"][0])
    del broken[missing]
    payload["data"] = [payload["data"][1], broken]

    result = parse_arbeitnow(payload)

    assert len(result.postings) == 1
    [failure] = result.failures
    assert failure.raw == broken
    assert missing in failure.reason


def test_blank_title_is_a_failure(payload: dict[str, Any]) -> None:
    payload["data"] = [{**payload["data"][0], "title": "   "}]
    result = parse_arbeitnow(payload)
    assert result.postings == []
    assert len(result.failures) == 1


def test_an_item_that_is_not_an_object_is_a_failure(payload: dict[str, Any]) -> None:
    payload["data"] = ["not a posting"]
    result = parse_arbeitnow(payload)
    assert result.postings == []
    assert result.failures[0].raw == "not a posting"


@pytest.mark.parametrize("bad", [{}, {"data": None}, {"data": "oops"}])
def test_a_response_without_a_data_list_raises(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="no 'data' list"):
        parse_arbeitnow(bad)


def client_returning(body: Any) -> tuple[httpx.Client, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_fetch_page_asks_the_api_for_the_requested_page(payload: dict[str, Any]) -> None:
    client, seen = client_returning(payload)

    result = fetch_page(client, API_URL, page=2)

    assert result == payload
    assert str(seen[0].url) == f"{API_URL}?page=2"


def test_fetch_page_starts_at_page_one(payload: dict[str, Any]) -> None:
    client, seen = client_returning(payload)
    fetch_page(client, API_URL)
    assert seen[0].url.params["page"] == "1"


@pytest.mark.parametrize("bad", [{}, {"data": None}, ["not", "an", "object"], "oops"])
def test_fetch_page_rejects_a_response_without_a_data_list(bad: Any) -> None:
    client, _ = client_returning(bad)

    with pytest.raises(FetchError) as caught:
        fetch_page(client, API_URL)

    assert caught.value.error_type == "bad_response"
    assert "no 'data' list" in caught.value.reason


def test_fetch_page_passes_on_a_failed_request() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503)))

    with pytest.raises(FetchError) as caught:
        fetch_page(client, API_URL)

    assert caught.value.error_type == "http_error"
