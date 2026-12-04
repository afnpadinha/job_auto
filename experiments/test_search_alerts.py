"""Tests for the alert search experiment. No real network: a fake transport answers.

Run with: uv run pytest experiments
"""

import csv
import json
from pathlib import Path

import httpx
import pytest
import search_alerts as sa

from job_scout.http import HttpError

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


def test_domain_of_drops_www_and_port() -> None:
    """The host is compared without `www.` and without a port."""
    assert sa.domain_of("https://www.example.com:8080/a?b=1") == "example.com"
    assert sa.domain_of("not a url") == ""


def test_on_domain_matches_subdomains_but_not_lookalikes() -> None:
    """`jobs.lever.co` is on `lever.co`; `notlever.co` and `lever.co.evil.com` are not."""
    assert sa.on_domain("jobs.lever.co", ["lever.co"])
    assert sa.on_domain("lever.co", ["lever.co"])
    assert not sa.on_domain("notlever.co", ["lever.co"])
    assert not sa.on_domain("lever.co.evil.com", ["lever.co"])


def test_build_payload_sends_filters_only_when_given() -> None:
    """An empty filter must not be sent at all."""
    assert sa.build_payload("q") == {"query": "q", "count": sa.RESULTS_PER_SEARCH}
    payload = sa.build_payload("q", include=["a.com"], exclude=["b.com"])
    assert payload["includeDomains"] == ["a.com"]
    assert payload["excludeDomains"] == ["b.com"]


def test_tag_hit_labels_platform_name_and_other() -> None:
    """ATS wins over NAME; a domain without the company's name is `other`."""
    ats = sa.Hit("t", "https://jobs.smartrecruiters.com/x", "jobs.smartrecruiters.com")
    own = sa.Hit("t", "https://acme.example/careers", "acme.example")
    board = sa.Hit("t", "https://builtin.com/job/1", "builtin.com")
    assert sa.tag_hit(ats, "Acme GmbH") == "ATS"
    assert sa.tag_hit(own, "Acme GmbH") == "NAME"
    assert sa.tag_hit(board, "Acme GmbH") == "other"
    assert sa.tag_hit(board, "") == "other"


def test_title_matches_ignores_case_spacing_and_site_suffix() -> None:
    """The same job with a site suffix matches; a different job does not."""
    wanted = "Data Engineer – Python (m/f/x)"
    assert sa.title_matches(wanted, "Acme GmbH Data Engineer - Python (m/f/x) | SmartRecruiters")
    assert sa.title_matches(wanted, "DATA ENGINEER PYTHON (m/f/x)")
    assert not sa.title_matches(wanted, "Senior Python Software Engineer")
    assert not sa.title_matches("", "anything")


def test_judge_orders_found_over_company_only_over_board_only() -> None:
    """Employer page with the same title beats the others; nothing useful gives none."""
    own = sa.Hit("t", "https://own.example/1", "own.example")
    board = sa.Hit("t", "https://board.example/1", "board.example")
    assert sa.judge([(board, "other", True), (own, "NAME", True)]) == ("found", own.url)
    assert sa.judge([(board, "other", True), (own, "ATS", False)]) == ("company only", own.url)
    assert sa.judge([(board, "other", True)]) == ("board only", board.url)
    assert sa.judge([(board, "other", False)]) == ("none", "")
    assert sa.judge([]) == ("none", "")


def test_search_sends_key_and_body_and_parses_hits_and_tokens() -> None:
    """The key goes in the Authorization header, the query in the JSON body."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=SAMPLE)

    result = sa.search(_client(handler), KEY, sa.build_payload("hello"))

    assert seen[0].headers["Authorization"] == f"Bearer {KEY}"
    assert json.loads(seen[0].content)["query"] == "hello"
    assert [h.domain for h in result.hits] == [
        "jobs.example-board.com", "jobs.smartrecruiters.com", "acme.example",
    ]  # fmt: skip
    assert result.tokens == 2377


def test_search_raises_on_429() -> None:
    """A reached limit is an HttpError with status 429, so the caller can stop."""
    client = _client(lambda request: httpx.Response(429, json={"msg": "limit"}))
    with pytest.raises(HttpError) as caught:
        sa.search(client, KEY, sa.build_payload("q"))
    assert caught.value.status == 429


def test_search_rejects_an_unexpected_answer() -> None:
    """An answer of the wrong shape is rejected, not half-read."""
    client = _client(lambda request: httpx.Response(200, json={"data": "nope"}))
    with pytest.raises(HttpError) as caught:
        sa.search(client, KEY, sa.build_payload("q"))
    assert caught.value.kind == "bad_response"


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
