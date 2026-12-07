"""Tests for the connected experiment: fake mailbox and fake search service, no real network.

Run with: uv run pytest experiments
"""

import csv
import json

import alerts_to_pages as atp
import httpx
import read_alerts
from test_read_alerts import JOB_1, JOB_2, FakeMailbox, _alert

from job_scout.apply_link.search import Hit, Outcome
from job_scout.sources.linkedin import AlertJob

KEY = "test-key-123"
PASSWORD = "app-password-123"
# One result on the employer's own domain, with the title of JOB_1 (Data Engineer, Acme GmbH).
ANSWER = {
    "data": {
        "webPages": {
            "value": [
                {"name": "Data Engineer | Acme", "url": "https://jobs.acme.example/careers/job/1"}
            ]
        }
    },
    "usage": {"input_tokens": 5, "output_tokens": 10},
}
_REAL_CLIENT = httpx.Client


def _run_main(
    monkeypatch, tmp_path, fake, handler, *extra: str, search_key: str | None = KEY
) -> int:
    for name in ("EMAIL", "APP_SPECIFIC_PASSWORD", "IMAP_HOST", "IMAP_PORT", "MAIL_FOLDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EMAIL", "someone@example.com")
    monkeypatch.setenv("APP_SPECIFIC_PASSWORD", PASSWORD)
    monkeypatch.delenv("LANGSEARCH_API_KEY", raising=False)
    if search_key:
        monkeypatch.setenv("LANGSEARCH_API_KEY", search_key)
    monkeypatch.setattr(
        "sys.argv",
        [
            "x",
            "--rows-out",
            str(tmp_path / "rows.csv"),
            "--out",
            str(tmp_path / "results.csv"),
            *extra,
        ],
    )
    monkeypatch.setattr(read_alerts, "connect_ssl", lambda host, port: fake)
    monkeypatch.setattr(
        atp.httpx, "Client", lambda: _REAL_CLIENT(transport=httpx.MockTransport(handler))
    )
    return atp.main()


def test_main_reads_the_mail_then_searches_each_job(monkeypatch, tmp_path, capsys) -> None:
    """Two jobs in the mail give two searches carrying only title, company and city."""
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["query"])
        return httpx.Response(200, json=ANSWER)

    fake = FakeMailbox({"Job Alerts": [_alert(JOB_1, JOB_2)]})
    assert _run_main(monkeypatch, tmp_path, fake, handler) == 0

    assert sent == ["Data Engineer Acme GmbH Berlin", "Backend Engineer Globex AG Hamburg"]
    shown = capsys.readouterr().out
    assert "[1/2] LI found" in shown and "https://jobs.acme.example/careers/job/1" in shown
    assert "*" in shown and "->  https://jobs.acme.example/careers" in shown  # picked + list page
    assert "[2/2] LI none" in shown  # the Acme page is not Globex's job
    assert KEY not in shown and PASSWORD not in shown
    rows = list(csv.DictReader((tmp_path / "results.csv").open(encoding="utf-8")))
    assert [r["linkedin_job_id"] for r in rows] == ["1", "2"]
    assert (tmp_path / "rows.csv").exists()
    assert ("closed",) in fake.calls


def test_main_needs_all_three_variables(monkeypatch, tmp_path) -> None:
    """Without the search key nothing is read from the mailbox and nothing is searched."""
    fake = FakeMailbox({"Job Alerts": [_alert(JOB_1)]})
    called: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(1)
        return httpx.Response(200, json=ANSWER)

    assert _run_main(monkeypatch, tmp_path, fake, handler, search_key=None) == 2
    assert fake.calls == [] and called == []


def test_main_reports_a_mailbox_error_without_searching(monkeypatch, tmp_path) -> None:
    """A missing folder is an error exit and no search is made."""
    called: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(1)
        return httpx.Response(200, json=ANSWER)

    assert _run_main(monkeypatch, tmp_path, FakeMailbox({}), handler) == 1
    assert called == []


def test_search_jobs_stops_at_the_first_429_and_keeps_what_it_has() -> None:
    """After a 429 no more calls are made; earlier results are kept."""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, json=ANSWER)
        return httpx.Response(429, json={"msg": "limit"})

    jobs = [AlertJob(*JOB_1), AlertJob(*JOB_2), AlertJob("3", "Data Analyst", "Initech", "Munich")]
    shown: list[int] = []
    run = atp.search_jobs(
        _REAL_CLIENT(transport=httpx.MockTransport(handler)),
        KEY,
        jobs,
        lambda number, job, outcome: shown.append(number),
    )
    assert run.limit_reached and len(calls) == 2 and shown == [1]
    assert run.verdicts == {"found": 1} and run.tokens == 15


def test_search_jobs_skips_a_failed_search_and_goes_on() -> None:
    """A server error for one job is logged and the next job is still searched."""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(500, json={})
        return httpx.Response(200, json=ANSWER)

    run = atp.search_jobs(
        _REAL_CLIENT(transport=httpx.MockTransport(handler)),
        KEY,
        [AlertJob(*JOB_1), AlertJob(*JOB_2)],
        lambda *args: None,
    )
    assert not run.limit_reached and len(calls) == 2 and sum(run.verdicts.values()) == 1


def test_main_exits_with_1_when_a_limit_is_reached(monkeypatch, tmp_path) -> None:
    """A 429 ends the run with exit code 1, and the results file is still written."""
    fake = FakeMailbox({"Job Alerts": [_alert(JOB_1, JOB_2)]})
    code = _run_main(
        monkeypatch, tmp_path, fake, lambda request: httpx.Response(429, json={"msg": "limit"})
    )
    assert code == 1 and (tmp_path / "results.csv").exists()


def test_format_hits_marks_the_picked_result_and_shows_the_list_page() -> None:
    """Every result gets a line; the picked one has a star; a board has no list page."""
    outcome = Outcome(
        marked=[
            (
                Hit("Data Engineer", "https://www.linkedin.com/jobs/view/1", "linkedin.com"),
                "other",
                True,
            ),
            (
                Hit(
                    "Data Engineer", "https://jobs.acme.example/careers/job/1", "jobs.acme.example"
                ),
                "NAME",
                True,
            ),
        ],
        verdict="found",
        url="https://jobs.acme.example/careers/job/1",
        tokens=1,
    )
    first, second = atp.format_hits(outcome)
    assert first.lstrip().startswith("1 other title") and first.endswith("->  -")
    assert second.lstrip().startswith("* 2 NAME  title")
    assert second.endswith("->  https://jobs.acme.example/careers")


def _extra_csv(tmp_path):
    path = tmp_path / "extra.csv"
    path.write_text(
        "linkedin_job_id,title,company,city\n"
        "an1,Site Engineer,Umbrella,Wien\nan2,Designer,Hooli,Graz\nan3,Tester,Soylent,Linz\n",
        encoding="utf-8",
    )
    return path


def test_mix_alternates_and_keeps_the_longer_tail() -> None:
    """One from each list in turn; when one runs out the rest of the other follows."""
    a, b, c = (AlertJob(str(n), "T", "C", "X") for n in "abc")
    x, y, z = (AlertJob(str(n), "T", "C", "X") for n in "xyz")
    assert atp.mix([a, b, c], [x]) == [a, x, b, c]
    assert atp.mix([a], [x, y, z]) == [a, x, y, z]
    assert atp.mix([], []) == []


def test_main_mixes_in_the_extra_jobs_and_labels_them(monkeypatch, tmp_path, capsys) -> None:
    """Mail jobs and extra jobs alternate in the run, each line tagged LI or AN."""
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["query"])
        return httpx.Response(200, json=ANSWER)

    fake = FakeMailbox({"Job Alerts": [_alert(JOB_1, JOB_2)]})
    extra = _extra_csv(tmp_path)
    code = _run_main(monkeypatch, tmp_path, fake, handler, "--extra-rows", str(extra))
    assert code == 0
    assert sent == [
        "Data Engineer Acme GmbH Berlin",
        "Site Engineer Umbrella Wien",
        "Backend Engineer Globex AG Hamburg",
        "Designer Hooli Graz",
        "Tester Soylent Linz",
    ]
    shown = capsys.readouterr().out
    assert "[1/5] LI" in shown and "[2/5] AN" in shown and "[5/5] AN" in shown
    assert "2 different jobs from LinkedIn (LI) and 3 extra (AN)" in shown


def test_main_honours_the_extra_limit(monkeypatch, tmp_path) -> None:
    """With --extra-limit 1 only the first extra job is searched."""
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["query"])
        return httpx.Response(200, json=ANSWER)

    fake = FakeMailbox({"Job Alerts": [_alert(JOB_1)]})
    extra = _extra_csv(tmp_path)
    args = ("--extra-rows", str(extra), "--extra-limit", "1")
    assert _run_main(monkeypatch, tmp_path, fake, handler, *args) == 0
    assert sent == ["Data Engineer Acme GmbH Berlin", "Site Engineer Umbrella Wien"]


def test_main_stops_early_when_the_extra_file_is_missing(monkeypatch, tmp_path) -> None:
    """A wrong path is reported before the mailbox is opened or anything is searched."""
    fake = FakeMailbox({"Job Alerts": [_alert(JOB_1)]})
    missing = str(tmp_path / "nope.csv")
    code = _run_main(
        monkeypatch,
        tmp_path,
        fake,
        lambda r: httpx.Response(200, json=ANSWER),
        "--extra-rows",
        missing,
    )
    assert code == 2 and fake.calls == []
