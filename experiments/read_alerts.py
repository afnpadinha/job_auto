r"""Experiment, step 2: read the LinkedIn alerts in `Job Alerts` and list the jobs they hold.

Opens only the `Job Alerts` folder read-only (BODY.PEEK, so the messages stay unread), reads the
newest emails, parses them with `job_scout.sources.linkedin` and writes each job once to a CSV
that `search_alerts.py` can read. Raw emails are never saved, and no LinkedIn link is opened.

Settings are the same as in check_mailbox.py, and come from the environment only. This script
uses code from src/, so the image needs a rebuild (`--build`) the first time:
    docker compose run --build --rm --no-deps -v "$PWD/experiments:/app/experiments" worker \\
        /app/.venv/bin/python experiments/read_alerts.py
"""

import argparse
import csv
import imaplib
import logging
from dataclasses import dataclass
from pathlib import Path

from check_mailbox import (
    EMAIL_VARIABLE,
    PASSWORD_VARIABLE,
    MailboxError,
    Settings,
    connect_ssl,
    log_in,
    select_folder,
    settings_from_environment,
)

from job_scout.sources.linkedin import (
    JOB_ID,
    VIEW_JOB_PREFIX,
    AlertJob,
    alert_text,
    parse_alert,
    parse_alert_text,
)

logger = logging.getLogger("read_alerts")

DEFAULT_LIMIT = 50
LAYOUT_CONTEXT = 8  # lines shown above each unreadable `View job:` line
MASK_WIDTH = 70
# PEEK is what keeps the messages unread: a plain BODY[] fetch would flag them as seen.
MESSAGE_REQUEST = "(BODY.PEEK[])"


@dataclass(frozen=True)
class AlertsResult:
    """What the emails held."""

    emails: int
    emails_with_jobs: int
    listed: int  # jobs counted every time they appear
    jobs: list[AlertJob]  # each job once, from its newest email


def fetch_messages(connection: imaplib.IMAP4_SSL, folder: str, limit: int) -> list[bytes]:
    """Read the newest `limit` messages of one folder, read-only, newest first.

    Raises:
        MailboxError: If the folder cannot be opened or a message cannot be read.
    """
    total = select_folder(connection, folder)
    messages: list[bytes] = []
    for number in range(total, max(total - limit, 0), -1):
        status, parts = connection.fetch(str(number), MESSAGE_REQUEST)
        if status != "OK":
            raise MailboxError(f"Could not read message {number} of {total}")
        messages += [part[1] for part in parts if isinstance(part, tuple)]
    return messages


def read_messages(settings: Settings, limit: int) -> list[bytes]:
    """Connect, log in and read the newest `limit` messages of the configured folder.

    Raises:
        MailboxError: If the server cannot be reached or refuses, or the folder cannot be read.
    """
    try:
        with connect_ssl(settings.host, settings.port) as connection:
            log_in(connection, settings.email, settings.password)
            return fetch_messages(connection, settings.folder, limit)
    except (OSError, imaplib.IMAP4.error) as error:
        raise MailboxError(f"Could not talk to the mail server: {type(error).__name__}") from error


def collect(messages: list[bytes]) -> AlertsResult:
    """Parse every message and keep each job once, the first time it is seen.

    Pass the messages newest first, so a job that appears in several emails keeps its newest row.
    """
    unique: dict[str, AlertJob] = {}
    with_jobs = listed = 0
    for raw in messages:
        jobs = parse_alert(raw)
        with_jobs += bool(jobs)
        listed += len(jobs)
        for job in jobs:
            unique.setdefault(job.linkedin_job_id, job)
    return AlertsResult(len(messages), with_jobs, listed, list(unique.values()))


def mask_line(line: str) -> str:
    """Hide what a line says and keep its shape: letters become a/A, digits 9, the rest stays."""
    shape = "".join(
        "9" if c.isdigit() else ("A" if c.isupper() else "a") if c.isalpha() else c for c in line
    )
    return shape if len(shape) <= MASK_WIDTH else f"{shape[:MASK_WIDTH]}... ({len(shape)} chars)"


def failed_layouts(messages: list[bytes], context: int = LAYOUT_CONTEXT) -> list[list[str]]:
    """The masked lines above every `View job:` line the parser could not turn into a job.

    Shows how the layout differs from the one the parser knows, without showing any content.
    """
    layouts: list[list[str]] = []
    for raw in messages:
        text = alert_text(raw)
        if not text:
            continue
        read = {job.linkedin_job_id for job in parse_alert_text(text)}
        lines = [line.strip() for line in text.splitlines()]
        for index, line in enumerate(lines):
            found = JOB_ID.search(line)
            if line.startswith(VIEW_JOB_PREFIX) and not (found and found.group(1) in read):
                above = lines[max(index - context, 0) : index + 1]
                layouts.append([mask_line(text_line) or "(blank)" for text_line in above])
    return layouts


def write_rows(path: Path, jobs: list[AlertJob]) -> None:
    """Write the jobs in the columns `search_alerts.py` reads."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["linkedin_job_id", "title", "company", "city"])
        writer.writerows([job.linkedin_job_id, job.title, job.company, job.city] for job in jobs)


def main() -> int:
    """Read the alerts and write the jobs. Returns the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=Path("experiments/out/linkedin_rows.csv"))
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="newest emails to read")
    parser.add_argument(
        "--layout", action="store_true", help="show the masked shape of blocks that cannot be read"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    settings = settings_from_environment()
    if settings is None:
        logger.error("Need %s and %s in the environment", EMAIL_VARIABLE, PASSWORD_VARIABLE)
        return 2
    try:
        messages = read_messages(settings, args.limit)
    except MailboxError as error:
        logger.error("%s", error)
        return 1

    result = collect(messages)
    write_rows(args.out, result.jobs)
    companies = sorted({job.company for job in result.jobs})
    print(f'Read {result.emails} emails from "{settings.folder}",', end=" ")
    print(f"{result.emails_with_jobs} with jobs.")
    print(f"{result.listed} jobs listed, {len(result.jobs)} different, {len(companies)} companies.")
    for job in result.jobs:
        print(f"  {job.company[:34]:34} | {job.title[:52]:52} | {job.city}")
    print(f"\nThe different jobs are in {args.out}. No message was marked as read.")
    if args.layout:
        for number, lines in enumerate(failed_layouts(messages), 1):
            print(f"\nUnreadable block {number} (shape only, last line is `View job:`):")
            print("\n".join(f"  | {line}" for line in lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
