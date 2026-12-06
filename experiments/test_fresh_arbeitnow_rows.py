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

ENGLISH = (
    "<p>We are looking for an experienced engineer to join our team and build reliable software "
    "for our customers. You will work with a friendly team and write clean, tested code.</p>"
)
GERMAN = (
    "<p>Wir suchen einen erfahrenen Entwickler für unser Team, der gemeinsam mit unseren Kunden "
    "zuverlässige Software entwickelt. Wir bieten ein flexibles Arbeitsumfeld und viele "
    "Vorteile.</p>"
)


ANY_URL = "https://www.arbeitnow.com/jobs/companies/acme/python-developer-1"


def item(
    title: str = "Python Developer",
    company: str = "Acme",
    location: str = "Berlin",
    description: str = ENGLISH,
    url: str = "https://www.arbeitnow.com/jobs/companies/acme/python-developer-1",
) -> dict:
    """One posting as the Arbeitnow API sends it (only the fields this step reads)."""
    return {
        "title": title,
        "company_name": company,
        "location": location,
        "slug": "x",
        "url": url,
        "description": description,
    }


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
        ["an001", "Python Developer", "Acme", "Berlin", ANY_URL],
        ["an002", "Cook", "Beta", "Wien", ANY_URL],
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
        assert next(csv.reader(handle)) == [
            "linkedin_job_id",
            "title",
            "company",
            "city",
            "board_url",
        ]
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


# ---- the language gate ---------------------------------------------------------------------


def test_with_the_gate_a_german_posting_is_left_out_and_without_it_kept() -> None:
    """With the gate a German posting is left out and without it kept."""
    items = [item("Entwickler", "Firma", description=GERMAN), item("Developer", "Acme")]

    assert [row[2] for row in fresh_rows(items, set(), 10, english_only=True)] == ["Acme"]
    assert [row[2] for row in fresh_rows(items, set(), 10)] == ["Firma", "Acme"]


def test_the_ids_have_no_gaps_where_the_gate_left_a_posting_out() -> None:
    """The ids have no gaps where the gate left a posting out."""
    items = [item("Entwickler", "Firma", description=GERMAN), item("Dev", "Acme"), item("Ops", "B")]

    rows = fresh_rows(items, set(), 10, english_only=True)

    assert [row[0] for row in rows] == ["an001", "an002"]


def test_run_applies_the_gate_and_says_how_many_it_left_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Run applies the gate and says how many it left out."""
    client, _ = client_for({"data": [item("Entwickler", "Firma", description=GERMAN), item()]})
    out = tmp_path / "rows.csv"

    run(client, out, 100, overwrite=False)

    with out.open(newline="", encoding="utf-8") as handle:
        assert [row["company"] for row in csv.DictReader(handle)] == ["Acme"]
    assert "Language gate: 1 unseen postings are not English." in capsys.readouterr().out


def test_run_keeps_every_language_when_asked(tmp_path: Path) -> None:
    """Run keeps every language when asked."""
    client, _ = client_for({"data": [item("Entwickler", "Firma", description=GERMAN), item()]})
    out = tmp_path / "rows.csv"

    run(client, out, 100, overwrite=False, english_only=False)

    with out.open(newline="", encoding="utf-8") as handle:
        assert len(list(csv.DictReader(handle))) == 2


def test_a_posting_without_an_address_has_an_empty_board_url() -> None:
    """A posting without an address has an empty board url."""
    posting = item() | {"url": None}

    assert fresh_rows([posting], set(), 10)[0][4] == ""


def test_the_board_url_is_trimmed() -> None:
    """The board url is trimmed."""
    assert fresh_rows([item(url="  https://x.test/a  ")], set(), 10)[0][4] == "https://x.test/a"


def test_shorter_rows_are_padded_so_every_line_has_every_column(tmp_path: Path) -> None:
    """Shorter rows are padded so every line has every column."""
    path = tmp_path / "rows.csv"
    write_rows(path, [["hi001", "Dev", "Acme", "Remote"]])

    with path.open(newline="", encoding="utf-8") as handle:
        assert list(csv.reader(handle))[1] == ["hi001", "Dev", "Acme", "Remote", ""]
