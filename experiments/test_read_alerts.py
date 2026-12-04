"""Tests for the alert reader. No real mail server: a fake IMAP connection answers.

Run with: uv run pytest experiments
"""

import csv
from email.message import EmailMessage

import read_alerts as ra
import search_alerts
from check_mailbox import MailboxError
from test_check_mailbox import FakeImap

from job_scout.sources.linkedin import AlertJob

TRACKING = "A" * 50


def _alert(*jobs: tuple[str, str, str, str], sender: str = "alerts@linkedin.com") -> bytes:
    """A made-up alert email: each job is (id, title, company, city)."""
    body = "Your job alert for Engineer\n"
    for job_id, title, company, city in jobs:
        body += (
            f"{title}\n{company}\n{city}\n\nView job: "
            f"https://www.linkedin.com/comm/jobs/view/{job_id}/?trackingId={TRACKING}\n\n"
        )
    message = EmailMessage()
    message["From"] = sender
    message.set_content(body, cte="quoted-printable")
    return message.as_bytes()


JOB_1 = ("1", "Data Engineer", "Acme GmbH", "Berlin")
JOB_2 = ("2", "Backend Engineer", "Globex AG", "Hamburg")
JOB_3 = ("3", "Data Analyst", "Initech", "Munich")


class FakeMailbox(FakeImap):
    """A FakeImap whose fetch returns whole messages, one per sequence number."""

    def fetch(self, sequence: str, request: str) -> tuple[str, list]:
        """Return the message with that number, and remember what was asked for."""
        self.calls.append(("fetch", sequence, request))
        raw = self.folders[self.selected][int(sequence) - 1]
        return "OK", [(f"{sequence} (BODY[] {{{len(raw)}}}".encode(), raw), b")"]


def test_fetch_messages_reads_the_newest_first_with_peek() -> None:
    """The last N messages, newest first, one fetch each, read-only and with BODY.PEEK."""
    mails = [_alert(JOB_1), _alert(JOB_2), _alert(JOB_3)]
    fake = FakeMailbox({"Job Alerts": mails})
    got = ra.fetch_messages(fake, "Job Alerts", limit=2)
    assert got == [mails[2], mails[1]]
    assert [c for c in fake.calls if c[0] == "select"] == [("select", '"Job Alerts"', True)]
    assert [c[1:] for c in fake.calls if c[0] == "fetch"] == [
        ("3", "(BODY.PEEK[])"),
        ("2", "(BODY.PEEK[])"),
    ]


def test_fetch_messages_with_a_limit_above_the_count_reads_everything() -> None:
    """A limit larger than the folder reads every message once."""
    fake = FakeMailbox({"Job Alerts": [_alert(JOB_1), _alert(JOB_2)]})
    assert len(ra.fetch_messages(fake, "Job Alerts", limit=50)) == 2


def test_fetch_messages_on_an_empty_folder() -> None:
    """Nothing to read means no fetch."""
    fake = FakeMailbox({"Job Alerts": []})
    assert ra.fetch_messages(fake, "Job Alerts", limit=5) == []
    assert not [c for c in fake.calls if c[0] == "fetch"]


def test_collect_keeps_each_job_once_and_counts() -> None:
    """A job in two emails is listed twice but kept once; mail from others holds no jobs."""
    messages = [
        _alert(JOB_2, JOB_1),
        _alert(JOB_1, JOB_3),
        _alert(JOB_3, sender="someone@example.com"),
    ]
    result = ra.collect(messages)
    assert (result.emails, result.emails_with_jobs, result.listed) == (3, 2, 4)
    assert [job.linkedin_job_id for job in result.jobs] == ["2", "1", "3"]


def test_the_rows_file_can_be_read_by_the_search_script(tmp_path) -> None:
    """The CSV has exactly the columns search_alerts.py expects."""
    path = tmp_path / "rows.csv"
    ra.write_rows(path, [AlertJob(*JOB_1), AlertJob("9", "Title, with comma", "A & B", "Wien")])
    rows = search_alerts.read_rows(path)
    assert [(r.linkedin_job_id, r.title, r.company, r.city) for r in rows] == [
        JOB_1,
        ("9", "Title, with comma", "A & B", "Wien"),
    ]


def _run_main(monkeypatch, tmp_path, fake, *extra: str, with_settings: bool = True) -> int:
    for name in ("EMAIL", "APP_SPECIFIC_PASSWORD", "IMAP_HOST", "IMAP_PORT", "MAIL_FOLDER"):
        monkeypatch.delenv(name, raising=False)
    if with_settings:
        monkeypatch.setenv("EMAIL", "someone@example.com")
        monkeypatch.setenv("APP_SPECIFIC_PASSWORD", "app-password-123")
    monkeypatch.setattr("sys.argv", ["x", "--out", str(tmp_path / "out" / "rows.csv"), *extra])
    monkeypatch.setattr(ra, "connect_ssl", lambda host, port: fake)
    return ra.main()


def test_main_writes_the_rows_and_prints_the_counts(monkeypatch, tmp_path, capsys) -> None:
    """End to end on a fake mailbox: rows on disk, counts on screen, no password anywhere."""
    fake = FakeMailbox({"Job Alerts": [_alert(JOB_1), _alert(JOB_1, JOB_2)]})
    assert _run_main(monkeypatch, tmp_path, fake) == 0
    shown = capsys.readouterr().out
    assert "Read 2 emails" in shown and "3 jobs listed, 2 different, 2 companies" in shown
    assert "app-password-123" not in shown
    rows = list(csv.DictReader((tmp_path / "out" / "rows.csv").open(encoding="utf-8")))
    assert [r["linkedin_job_id"] for r in rows] == ["1", "2"]
    assert fake.calls[-1] == ("closed",)


def test_main_honours_the_limit(monkeypatch, tmp_path) -> None:
    """With --limit 1 only the newest email is read."""
    fake = FakeMailbox({"Job Alerts": [_alert(JOB_1), _alert(JOB_2)]})
    assert _run_main(monkeypatch, tmp_path, fake, "--limit", "1") == 0
    rows = list(csv.DictReader((tmp_path / "out" / "rows.csv").open(encoding="utf-8")))
    assert [r["linkedin_job_id"] for r in rows] == ["2"]


def test_main_needs_the_settings(monkeypatch, tmp_path) -> None:
    """Without email and password it exits with 2 and connects to nothing."""
    fake = FakeMailbox({})
    assert _run_main(monkeypatch, tmp_path, fake, with_settings=False) == 2
    assert fake.calls == []


def test_main_reports_a_missing_folder(monkeypatch, tmp_path, caplog) -> None:
    """A missing folder is an error exit and writes no rows file."""
    assert _run_main(monkeypatch, tmp_path, FakeMailbox({})) == 1
    assert "Create it in iCloud Mail" in caplog.text
    assert not (tmp_path / "out" / "rows.csv").exists()


def test_a_message_that_cannot_be_fetched_is_an_error() -> None:
    """A failed fetch stops the read instead of silently skipping a message."""

    class Failing(FakeMailbox):
        def fetch(self, sequence: str, request: str) -> tuple[str, list]:
            return "NO", []

    try:
        ra.fetch_messages(Failing({"Job Alerts": [_alert(JOB_1)]}), "Job Alerts", limit=1)
    except MailboxError as error:
        assert "message 1" in str(error)
    else:
        raise AssertionError("expected a MailboxError")


def test_collect_keeps_the_row_from_the_newest_email() -> None:
    """When the same job differs between emails, the first (newest) email's row is kept."""
    newest = ("1", "Data Engineer", "Acme GmbH", "Berlin")
    older = ("1", "Data Engineer", "Acme GmbH", "Old City")
    result = ra.collect([_alert(newest), _alert(older)])
    assert [job.city for job in result.jobs] == ["Berlin"]


def _odd_alert() -> bytes:
    """An alert whose block is too long to be a title, company, city and one badge."""
    body = (
        "Your job alert for Engineer\n\n"
        "Secret Title\nSecret Company\nSecret City\nBadge one\nBadge two\nBadge three\n"
        "View job: https://www.linkedin.com/comm/jobs/view/77/?trackingId=abc\n"
    )
    message = EmailMessage()
    message["From"] = "alerts@linkedin.com"
    message.set_content(body, cte="quoted-printable")
    return message.as_bytes()


def test_mask_line_keeps_the_shape_and_hides_the_words() -> None:
    """Letters, digits and punctuation keep their kind; no readable character survives."""
    assert ra.mask_line("Data Eng. 42 (m/f)") == "Aaaa Aaa. 99 (a/a)"
    assert ra.mask_line("") == ""
    assert ra.mask_line("x" * 100) == "a" * ra.MASK_WIDTH + "... (100 chars)"


def test_failed_layouts_shows_only_unreadable_blocks_and_only_their_shape() -> None:
    """A readable alert gives nothing; an odd one gives its masked lines, never its words."""
    assert ra.failed_layouts([_alert(JOB_1)]) == []
    [layout] = ra.failed_layouts([_odd_alert()])
    joined = "\n".join(layout)
    assert layout[-1].startswith("Aaaa aaa:") and "(blank)" in layout
    assert "Secret" not in joined and "77" not in joined and "abc" not in joined


def test_main_layout_flag_prints_the_shapes(monkeypatch, tmp_path, capsys) -> None:
    """With --layout the unreadable block is printed in shape; without it nothing is."""
    fake = FakeMailbox({"Job Alerts": [_odd_alert()]})
    assert _run_main(monkeypatch, tmp_path, fake, "--layout") == 0
    shown = capsys.readouterr().out
    assert "Unreadable block 1" in shown and "Secret" not in shown
    fake = FakeMailbox({"Job Alerts": [_odd_alert()]})
    assert _run_main(monkeypatch, tmp_path, fake) == 0
    assert "Unreadable block" not in capsys.readouterr().out
