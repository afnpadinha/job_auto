"""Tests for the alert search experiment. No real network: a fake transport answers.

Run with: uv run pytest experiments
"""

import csv
import json
from pathlib import Path

import httpx
import search_alerts as sa

# Shaped like an answer of the search service, with made-up companies.
SAMPLE = {
    "code": 200,
    "data": {
        "_type": "SearchResponse",
        "webPages": {
            "value": [
                {
                    "name": "Data Engineer @ Acme GmbH | Example Job Board",
                    "url": "https://jobs.example-board.com/companies/acme/jobs/1",
                    "snippet": "...",
                },
                {
                    "name": "Acme GmbH Data Engineer | SmartRecruiters",
                    "url": "https://jobs.smartrecruiters.com/AcmeGmbH/1000-data-engineer",
                    "snippet": "...",
                },
                {"name": "Careers at Acme", "url": "https://www.acme.example/careers"},
            ]
        },
    },
    "usage": {"input_tokens": 9, "output_tokens": 2368},
}
KEY = "test-key-123"
ROW = sa.AlertRow("1", "AI Engineer", "Acme GmbH", "Berlin")


# Kept before any test patches `httpx.Client`, so the fake client can still be built from it.
_REAL_CLIENT = httpx.Client


def _client(handler) -> httpx.Client:
    return _REAL_CLIENT(transport=httpx.MockTransport(handler))


def _write_rows(path: Path) -> None:
    path.write_text(
        "linkedin_job_id,title,company,city\n1,AI Engineer,Acme GmbH,Berlin\n",
        encoding="utf-8",
    )


def test_read_rows(tmp_path: Path) -> None:
    """The CSV columns become `AlertRow` fields."""
    path = tmp_path / "rows.csv"
    _write_rows(path)
    assert sa.read_rows(path) == [ROW]


def test_main_needs_the_key(monkeypatch) -> None:
    """With no key in the environment it stops with exit code 2 and calls nothing."""
    monkeypatch.delenv(sa.KEY_VARIABLE, raising=False)
    monkeypatch.setattr("sys.argv", ["x"])
    assert sa.main() == 2


def _run_main(monkeypatch, tmp_path: Path, handler, extra: list[str] = ()) -> tuple[int, Path]:
    rows, out = tmp_path / "rows.csv", tmp_path / "out" / "results.csv"
    _write_rows(rows)
    monkeypatch.setenv(sa.KEY_VARIABLE, KEY)
    monkeypatch.setattr("sys.argv", ["x", "--rows", str(rows), "--out", str(out), *extra])
    monkeypatch.setattr(sa.httpx, "Client", lambda: _client(handler))
    return sa.main(), out


def test_main_runs_search_a_only_and_never_prints_the_key(monkeypatch, tmp_path, capsys) -> None:
    """By default one search per row, results in the CSV, and the key appears nowhere."""
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=SAMPLE)

    code, out = _run_main(monkeypatch, tmp_path, handler)

    assert code == 0
    assert len(calls) == 1 and "excludeDomains" in calls[0] and "includeDomains" not in calls[0]
    records = list(csv.DictReader(out.open(encoding="utf-8")))
    assert len(records) == 3
    assert {r["tag"] for r in records} == {"ATS", "NAME", "other"}
    shown = capsys.readouterr().out
    assert KEY not in shown and KEY not in out.read_text(encoding="utf-8")
    assert "search A:" in shown and "search B" not in shown


def test_main_with_b_adds_the_second_search(monkeypatch, tmp_path) -> None:
    """`--with-b` sends search B after search A for each row."""
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=SAMPLE)

    code, _ = _run_main(monkeypatch, tmp_path, handler, extra=["--with-b"])

    assert code == 0
    assert "excludeDomains" in calls[0] and "includeDomains" in calls[1]


def test_main_stops_at_the_first_429(monkeypatch, tmp_path) -> None:
    """After a 429 it makes no further calls, keeps the CSV and returns 1."""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, json={"msg": "limit"})

    code, out = _run_main(monkeypatch, tmp_path, handler)

    assert code == 1
    assert len(calls) == 1
    assert out.exists()
