"""Tests for the mailbox check. No real mail server: a fake IMAP connection answers.

Run with: uv run pytest experiments
"""

import imaplib
from datetime import UTC, datetime

import check_mailbox as cm
import pytest

PASSWORD = "app-password-123"
EMAIL = "someone@example.com"


def _header(sender: str | None, date: str | None) -> bytes:
    lines = []
    if sender is not None:
        lines.append(f"From: {sender}")
    if date is not None:
        lines.append(f"Date: {date}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


ALERT = _header("Job Alerts <alerts@example.com>", "Thu, 04 Dec 2026 08:00:00 +0000")
OLDER = _header("alerts@example.com", "Mon, 24 Nov 2026 07:30:00 +0100")


class FakeImap:
    """Allows only login, select and fetch: any other call (store, copy, list...) fails the test."""

    def __init__(self, folders: dict[str, list[bytes]], *, accept_login: bool = True) -> None:
        """Create a mailbox with the given folders, each a list of raw header blocks."""
        self.folders = folders
        self.accept_login = accept_login
        self.calls: list[tuple] = []

    def __enter__(self) -> "FakeImap":
        """Behave like imaplib: usable in a `with` block."""
        return self

    def __exit__(self, *exc: object) -> None:
        """Record that the connection was closed."""
        self.calls.append(("closed",))

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        """Accept or refuse the login; a refusal quotes the password, like a careless server."""
        self.calls.append(("login", user))
        if not self.accept_login:
            raise imaplib.IMAP4.error(f"AUTHENTICATIONFAILED for {password}")
        return "OK", [b"logged in"]

    def select(self, name: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        """Open a folder if it exists and return its message count."""
        self.calls.append(("select", name, readonly))
        folder = name.strip('"')
        if folder not in self.folders:
            return "NO", [b"no such mailbox"]
        self.selected = folder
        return "OK", [str(len(self.folders[folder])).encode()]

    def fetch(self, sequence: str, request: str) -> tuple[str, list]:
        """Return the header block of every message in the selected folder."""
        self.calls.append(("fetch", sequence, request))
        parts: list = []
        for number, raw in enumerate(self.folders[self.selected], 1):
            parts += [(f"{number} (BODY[HEADER] {{{len(raw)}}}".encode(), raw), b")"]
        return "OK", parts

    def __getattr__(self, name: str):
        """Fail the test on any other IMAP call (store, copy, list, expunge...)."""
        raise AssertionError(f"the check must never call {name}")


def _read(fake: FakeImap, folder: str = "Job Alerts") -> cm.MailboxSummary:
    return cm.read_summary(
        EMAIL, PASSWORD, host="h", port=1, folder=folder, connect=lambda host, port: fake
    )


def test_summarize_counts_dates_and_senders() -> None:
    """The date range and sender counts come from the headers; a bad date or sender is tolerated."""
    summary = cm.summarize(
        [ALERT, OLDER, _header(None, "not a date"), _header("x@example.com", None)]
    )
    assert summary.count == 4
    assert summary.first == datetime(2026, 11, 24, 6, 30, tzinfo=UTC)
    assert summary.last == datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
    assert summary.senders == {"alerts@example.com": 2, "(no sender)": 1, "x@example.com": 1}


def test_summarize_empty_folder() -> None:
    """No messages gives a zero count and no dates."""
    summary = cm.summarize([])
    assert (summary.count, summary.first, summary.last) == (0, None, None)


def test_summarize_treats_a_date_without_zone_as_utc() -> None:
    """A missing time zone must not break comparing dates."""
    summary = cm.summarize([_header("a@example.com", "Thu, 04 Dec 2026 08:00:00"), ALERT])
    assert summary.first == summary.last == datetime(2026, 12, 4, 8, 0, tzinfo=UTC)


def test_reads_one_folder_read_only_with_peek() -> None:
    """Only the named folder is selected, read-only, and headers are fetched with BODY.PEEK."""
    fake = FakeImap({"Job Alerts": [ALERT, OLDER], "Other": [ALERT]})
    summary = _read(fake)
    selects = [call for call in fake.calls if call[0] == "select"]
    assert selects == [("select", '"Job Alerts"', True)]
    fetches = [call for call in fake.calls if call[0] == "fetch"]
    assert fetches == [("fetch", "1:2", "(BODY.PEEK[HEADER.FIELDS (FROM DATE)])")]
    assert summary.count == 2
    assert fake.calls[-1] == ("closed",)


def test_empty_folder_fetches_nothing() -> None:
    """An empty folder is reported as empty, without a fetch (which would fail on '1:0')."""
    fake = FakeImap({"Job Alerts": []})
    assert _read(fake).count == 0
    assert not [call for call in fake.calls if call[0] == "fetch"]


def test_missing_folder_gives_a_clear_error() -> None:
    """A missing folder says to create it, and no other folder is looked at."""
    fake = FakeImap({"Other": [ALERT]})
    with pytest.raises(cm.MailboxError, match="Create it in iCloud Mail"):
        _read(fake)
    assert not [call for call in fake.calls if call[0] == "fetch"]


def test_refused_login_does_not_leak_the_password() -> None:
    """The server's text (here, containing the password) never reaches the error message."""
    fake = FakeImap({"Job Alerts": []}, accept_login=False)
    with pytest.raises(cm.MailboxError) as caught:
        _read(fake)
    assert PASSWORD not in str(caught.value)
    assert "APP_SPECIFIC_PASSWORD" in str(caught.value)


def test_folder_name_with_a_quote_is_refused() -> None:
    """A quote in the name could change the IMAP command, so it is refused before any call."""
    fake = FakeImap({})
    with pytest.raises(cm.MailboxError):
        _read(fake, folder='Job" Alerts')
    assert not [call for call in fake.calls if call[0] == "select"]


def _run_main(monkeypatch, fake: FakeImap, *, with_settings: bool = True) -> int:
    for name in ("EMAIL", "APP_SPECIFIC_PASSWORD", "IMAP_HOST", "IMAP_PORT", "MAIL_FOLDER"):
        monkeypatch.delenv(name, raising=False)
    if with_settings:
        monkeypatch.setenv("EMAIL", EMAIL)
        monkeypatch.setenv("APP_SPECIFIC_PASSWORD", PASSWORD)
    monkeypatch.setattr(cm, "connect_ssl", lambda host, port: fake)
    return cm.main()


def test_main_prints_the_summary_and_never_the_password(monkeypatch, capsys) -> None:
    """The output has the count, dates and sender, and neither the password nor any subject."""
    fake = FakeImap({"Job Alerts": [ALERT, OLDER]})
    assert _run_main(monkeypatch, fake) == 0
    shown = capsys.readouterr().out
    assert "2 messages, 2026-11-24 to 2026-12-04" in shown
    assert "alerts@example.com" in shown
    assert PASSWORD not in shown


def test_main_needs_both_settings(monkeypatch) -> None:
    """Without the email and the password it stops with exit code 2 and connects to nothing."""
    fake = FakeImap({})
    assert _run_main(monkeypatch, fake, with_settings=False) == 2
    assert fake.calls == []


def test_main_reports_a_missing_folder_with_exit_code_1(monkeypatch, caplog) -> None:
    """A missing folder is an error exit, not a crash."""
    assert _run_main(monkeypatch, FakeImap({})) == 1
    assert "Create it in iCloud Mail" in caplog.text
