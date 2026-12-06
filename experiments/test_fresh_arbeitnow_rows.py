"""Tests for fresh_arbeitnow_rows.py, with a fake Arbeitnow server. No network.

Run with: uv run pytest experiments
"""

import csv
from pathlib import Path
from typing import Any

import httpx
import pytest
from fresh_arbeitnow_rows import (
    API_URL,
    fresh_rows,
    key_of,
    read_known,
    run,
    write_rows,
)


def item(title: str = "Python Developer", company: str = "Acme", location: str = "Berlin") -> dict:
    """One posting as the Arbeitnow API sends it (only the fields this step reads)."""
    return {"title": title, "company_name": company, "location": location, "slug": "x"}


def client_for(body: Any, status: int = 200) -> tuple[httpx.Client, list[httpx.Request]]:
    """A client whose server always answers with `body`, and the list of requests it saw."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_the_rows_have_an_id_title_company_and_city() -> None:
    """The rows have an id title company and city."""
    rows = fresh_rows([item(), item("Cook", "Beta", "Wien")], set(), 10)

    assert rows == [
        ["an001", "Python Developer", "Acme", "Berlin"],
        ["an002", "Cook", "Beta", "Wien"],
    ]


def test_only_the_first_limit_postings_are_taken_in_order() -> None:
    """Only the first limit postings are taken in order."""
    rows = fresh_rows([item(f"Job {n}") for n in range(5)], set(), 3)

    assert [row[1] for row in rows] == ["Job 0", "Job 1", "Job 2"]


def test_a_posting_of_the_last_run_is_skipped_whatever_its_case_accents_or_spacing() -> None:
    """A posting of the last run is skipped whatever its case accents or spacing."""
    known = {key_of("Python Developer", "Acme")}

    rows = fresh_rows(
        [item("PYTHON  developer", "ACME"), item("Köln Job", "Acme"), item("Other", "Acme")],
        known,
        10,
    )

    assert [row[1] for row in rows] == ["Köln Job", "Other"]
    assert [row[0] for row in rows] == ["an001", "an002"]  # ids count the rows kept


def test_the_same_posting_twice_in_the_list_is_one_row() -> None:
    """The same posting twice in the list is one row."""
    assert len(fresh_rows([item(), item()], set(), 10)) == 1


@pytest.mark.parametrize(
    "bad",
    [
        item(title=""),
        item(company=""),
        item(title="  "),
        {"company_name": "Acme"},
        {"title": "T"},
        "text",
        None,
        5,
        ["a"],
    ],
)
def test_a_posting_without_a_title_or_company_or_not_a_posting_is_skipped(bad: Any) -> None:
    """A posting without a title or company or not a posting is skipped."""
    assert [row[1] for row in fresh_rows([bad, item("Good")], set(), 10)] == ["Good"]


def test_a_missing_city_is_an_empty_cell() -> None:
    """A missing city is an empty cell."""
    posting = item()
    del posting["location"]

    assert fresh_rows([posting], set(), 10)[0][3] == ""


def test_the_rows_file_round_trips_and_the_known_pairs_are_read_back(tmp_path: Path) -> None:
    """The rows file round trips and the known pairs are read back."""
    path = tmp_path / "rows.csv"
    write_rows(path, [["an001", "Python, Developer", "Acme", "Berlin"]])

    with path.open(newline="", encoding="utf-8") as handle:
        assert next(csv.reader(handle)) == ["linkedin_job_id", "title", "company", "city"]
    assert read_known(path) == {key_of("Python, Developer", "Acme")}


def test_without_a_rows_file_nothing_is_known(tmp_path: Path) -> None:
    """Without a rows file nothing is known."""
    assert read_known(tmp_path / "missing.csv") == set()


def test_run_makes_one_request_and_writes_only_new_rows(tmp_path: Path) -> None:
    """Run makes one request and writes only new rows."""
    out = tmp_path / "arbeitnow_rows.csv"
    write_rows(out, [["an001", "Old Job", "Acme", "Berlin"]])
    client, seen = client_for({"data": [item("Old Job"), item("New Job")]})

    code = run(client, out, 100, overwrite=True)

    assert code == 0
    assert [str(request.url).split("?")[0] for request in seen] == [API_URL]
    with out.open(newline="", encoding="utf-8") as handle:
        assert [row["title"] for row in csv.DictReader(handle)] == ["New Job"]


def test_an_existing_file_is_not_replaced_without_overwrite(tmp_path: Path) -> None:
    """An existing file is not replaced without overwrite."""
    out = tmp_path / "arbeitnow_rows.csv"
    write_rows(out, [["an001", "Old Job", "Acme", "Berlin"]])
    before = out.read_text(encoding="utf-8")
    client, seen = client_for({"data": [item("New Job")]})

    code = run(client, out, 100, overwrite=False)

    assert code == 2
    assert seen == []
    assert out.read_text(encoding="utf-8") == before


@pytest.mark.parametrize(
    ("status", "body"), [(500, {}), (429, {}), (200, {"nodata": 1}), (200, [])]
)
def test_a_failed_or_odd_answer_leaves_the_old_file_alone(
    tmp_path: Path, status: int, body: Any
) -> None:
    """A failed or odd answer leaves the old file alone."""
    out = tmp_path / "arbeitnow_rows.csv"
    write_rows(out, [["an001", "Old Job", "Acme", "Berlin"]])
    before = out.read_text(encoding="utf-8")
    client, _ = client_for(body, status)

    assert run(client, out, 100, overwrite=True) == 1
    assert out.read_text(encoding="utf-8") == before


def test_a_new_file_is_written_when_there_is_none(tmp_path: Path) -> None:
    """A new file is written when there is none."""
    out = tmp_path / "sub" / "arbeitnow_rows.csv"
    client, _ = client_for({"data": [item()]})

    assert run(client, out, 100, overwrite=False) == 0
    assert out.exists()


def test_postings_of_another_known_file_are_skipped_and_the_output_need_not_exist(
    tmp_path: Path,
) -> None:
    """Postings of another known file are skipped and the output need not exist."""
    known = tmp_path / "old.csv"
    write_rows(known, [["an001", "Old Job", "Acme", "Berlin"]])
    out = tmp_path / "new" / "arbeitnow_rows.csv"
    client, _ = client_for({"data": [item("Old Job"), item("New Job")]})

    assert run(client, out, 100, overwrite=False, known_file=known) == 0

    with out.open(newline="", encoding="utf-8") as handle:
        assert [row["title"] for row in csv.DictReader(handle)] == ["New Job"]
