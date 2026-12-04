"""Experiment, step 1: look at the `Job Alerts` mailbox without reading any email.

Connects to iCloud Mail over IMAP, opens only the `Job Alerts` folder read-only and prints how
many messages it holds, the dates they span and who sent them. It never prints a subject or a
body, never marks a message as read and never lists the other folders.

Settings must be in the environment: EMAIL and APP_SPECIFIC_PASSWORD, and optionally
IMAP_HOST (imap.mail.me.com), IMAP_PORT (993) and MAIL_FOLDER (Job Alerts). Docker passes them
in from `.env` (`env_file` in docker-compose.yml); this code never opens that file, and never
prints the password. Run it in Docker, with the experiments folder mounted:
    docker compose run --rm --no-deps -v "$PWD/experiments:/app/experiments" worker \
        /app/.venv/bin/python experiments/check_mailbox.py
"""

import imaplib
import logging
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.utils import parseaddr, parsedate_to_datetime

logger = logging.getLogger("check_mailbox")

EMAIL_VARIABLE = "EMAIL"
PASSWORD_VARIABLE = "APP_SPECIFIC_PASSWORD"
DEFAULT_HOST = "imap.mail.me.com"
DEFAULT_PORT = 993
DEFAULT_FOLDER = "Job Alerts"
TIMEOUT_SECONDS = 30
# PEEK is what keeps the messages unread: a plain BODY[...] fetch would flag them as seen.
HEADERS_REQUEST = "(BODY.PEEK[HEADER.FIELDS (FROM DATE)])"


class MailboxError(Exception):
    """The mailbox could not be read. The message is safe to show: it never has the password."""


@dataclass(frozen=True)
class MailboxSummary:
    """What the headers say about the folder."""

    count: int
    first: datetime | None
    last: datetime | None
    senders: Counter[str]


@dataclass(frozen=True)
class Settings:
    """How to reach the mailbox. Never printed: it holds the password."""

    email: str
    password: str = field(repr=False)
    host: str
    port: int
    folder: str


def settings_from_environment() -> Settings | None:
    """Read the settings from the environment, or None if the email or password is missing."""
    email = os.environ.get(EMAIL_VARIABLE)
    password = os.environ.get(PASSWORD_VARIABLE)
    if not email or not password:
        return None
    return Settings(
        email=email,
        password=password,
        host=os.environ.get("IMAP_HOST") or DEFAULT_HOST,
        port=int(os.environ.get("IMAP_PORT") or DEFAULT_PORT),
        folder=os.environ.get("MAIL_FOLDER") or DEFAULT_FOLDER,
    )


def connect_ssl(host: str, port: int) -> imaplib.IMAP4_SSL:
    """Open an encrypted IMAP connection. Tests replace this with a fake."""
    return imaplib.IMAP4_SSL(host, port, timeout=TIMEOUT_SECONDS)


def _date_of(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    # Some senders omit the zone; assuming UTC keeps every date comparable.
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def summarize(headers: list[bytes]) -> MailboxSummary:
    """Count the messages and collect their dates and sender addresses.

    Args:
        headers: One raw header block (From and Date) per message.
    """
    senders: Counter[str] = Counter()
    dates: list[datetime] = []
    for raw in headers:
        message = message_from_bytes(raw, policy=policy.default)
        senders[parseaddr(str(message["From"] or ""))[1].lower() or "(no sender)"] += 1
        if (sent := _date_of(str(message["Date"]) if message["Date"] else None)) is not None:
            dates.append(sent)
    return MailboxSummary(len(headers), min(dates, default=None), max(dates, default=None), senders)


def log_in(connection: imaplib.IMAP4_SSL, email: str, password: str) -> None:
    """Log in to the mail server.

    Raises:
        MailboxError: If the login is refused.
    """
    try:
        connection.login(email, password)
    except imaplib.IMAP4.error as error:
        # The server's own text is dropped on purpose: only we know what is safe to show.
        raise MailboxError(
            "Login refused. Check EMAIL and APP_SPECIFIC_PASSWORD (an app password, "
            "not the Apple ID password)"
        ) from error


def select_folder(connection: imaplib.IMAP4_SSL, folder: str) -> int:
    """Open one folder read-only, and nothing else.

    Returns:
        The number of messages in the folder.

    Raises:
        MailboxError: If the folder does not exist or cannot be opened.
    """
    if '"' in folder:
        raise MailboxError("The folder name must not contain a double quote")
    status, data = connection.select(f'"{folder}"', readonly=True)
    if status != "OK":
        raise MailboxError(f'The folder "{folder}" does not exist. Create it in iCloud Mail first.')
    return int(data[0])


def fetch_headers(connection: imaplib.IMAP4_SSL, folder: str) -> list[bytes]:
    """Read the From and Date headers of every message in one folder, read-only.

    Raises:
        MailboxError: If the folder does not exist or cannot be read.
    """
    total = select_folder(connection, folder)
    if total == 0:
        return []
    status, parts = connection.fetch(f"1:{total}", HEADERS_REQUEST)
    if status != "OK":
        raise MailboxError(f'Could not read the headers of "{folder}"')
    return [part[1] for part in parts if isinstance(part, tuple)]


def read_summary(
    email: str,
    password: str,
    *,
    host: str,
    port: int,
    folder: str,
    connect: Callable[[str, int], imaplib.IMAP4_SSL],
) -> MailboxSummary:
    """Log in, read the folder's headers and summarise them.

    Raises:
        MailboxError: If the login is refused or the folder cannot be read.
    """
    with connect(host, port) as connection:
        log_in(connection, email, password)
        return summarize(fetch_headers(connection, folder))


def _day(moment: datetime | None) -> str:
    return moment.strftime("%Y-%m-%d") if moment else "unknown"


def main() -> int:
    """Print the summary of the folder. Returns the exit code."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    settings = settings_from_environment()
    if settings is None:
        logger.error("Need %s and %s in the environment", EMAIL_VARIABLE, PASSWORD_VARIABLE)
        return 2
    try:
        summary = read_summary(
            settings.email,
            settings.password,
            host=settings.host,
            port=settings.port,
            folder=settings.folder,
            connect=connect_ssl,
        )
    except MailboxError as error:
        logger.error("%s", error)
        return 1
    except (OSError, imaplib.IMAP4.error) as error:
        logger.error("Could not talk to the mail server: %s", type(error).__name__)
        return 1

    span = f"{_day(summary.first)} to {_day(summary.last)}"
    print(f'Folder "{settings.folder}": {summary.count} messages, {span}')
    for sender, count in summary.senders.most_common():
        print(f"  {count:4}  {sender}")
    print("No message was marked as read and no message body was downloaded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
