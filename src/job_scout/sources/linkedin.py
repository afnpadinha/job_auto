"""Parser for LinkedIn job alert emails.

An alert lists jobs as blocks in its plain-text part: the title, the company and the city on
three lines, then optional badge lines ("4 school alumni"), then `View job: <link>`. There is
no description and no company link: the email only points at the posting, so a later step has
to find the posting elsewhere. LinkedIn itself is never opened (alert emails only).
"""

import logging
import re
from dataclasses import dataclass
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr

logger = logging.getLogger(__name__)

LINKEDIN_DOMAIN = "@linkedin.com"
VIEW_JOB_PREFIX = "View job:"
HEADER_PREFIX = "Your job alert"
MAX_BLOCK_LINES = 4  # title, company, city and at most one badge line
# The id is the stable part of the link; the `?trackingId=` after it differs on every email.
JOB_ID = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(\d+)")


@dataclass(frozen=True)
class AlertJob:
    """One job from an alert email."""

    linkedin_job_id: str
    title: str
    company: str
    city: str


def _plain_text(message: EmailMessage) -> str | None:
    part = message.get_body(preferencelist=("plain",))
    # get_content undoes the quoted-printable encoding and the character set.
    return part.get_content() if part is not None else None


def _candidate_lines(lines: list[str], link_index: int) -> list[str]:
    """The three lines that should hold the title, company and city, in either known layout.

    Layout 1: title, company, city and an optional badge line, all in one paragraph right above
    `View job:`. Layout 2: the badge lines form their own paragraph (two lines at most) and
    the block sits above a blank line. Anything else gives no candidate.
    """
    start = link_index
    while start > 0 and lines[start - 1]:
        start -= 1
    paragraph = lines[start:link_index]
    if paragraph and paragraph[0].startswith(HEADER_PREFIX):
        paragraph = paragraph[1:]  # the alert's own heading is never part of a block
    if 3 <= len(paragraph) <= MAX_BLOCK_LINES:
        return paragraph[:3]
    if len(paragraph) > 2:
        return []
    position = start - 1
    while position >= 0 and not lines[position]:  # blank lines between the block and the badges
        position -= 1
    return lines[position - 2 : position + 1] if position >= 2 else []


def _block_above(lines: list[str], link_index: int) -> tuple[str, str, str] | None:
    """The title, company and city for the `View job:` line, or None if they cannot be read."""
    candidate = _candidate_lines(lines, link_index)
    # Three real lines never hold a link, a rule or an empty line: if they do, the layout is not
    # one we know and a guess would put wrong data in the row.
    if len(candidate) != 3 or any(
        not line
        or "http" in line
        or line.startswith((VIEW_JOB_PREFIX, HEADER_PREFIX))
        or set(line) <= {"-"}
        for line in candidate
    ):
        return None
    title, company, city = candidate
    return title, company, city


def parse_alert_text(text: str) -> list[AlertJob]:
    """Read the jobs out of the plain text of an alert.

    A `View job:` line whose block cannot be read is logged (with its job id) and skipped.
    """
    lines = [line.strip() for line in text.splitlines()]
    jobs: list[AlertJob] = []
    for index, line in enumerate(lines):
        if not line.startswith(VIEW_JOB_PREFIX):
            continue
        found = JOB_ID.search(line)
        if found is None:
            logger.warning("A 'View job' line has no job id, skipping it")
            continue
        block = _block_above(lines, index)
        if block is None:
            logger.warning("Could not read the title, company and city of job %s", found.group(1))
            continue
        jobs.append(AlertJob(found.group(1), *block))
    return jobs


def alert_text(raw: bytes) -> str | None:
    """The plain text of one raw email, or None if it is not from LinkedIn or has no plain part."""
    message = message_from_bytes(raw, policy=policy.default)
    if not parseaddr(str(message["From"] or ""))[1].lower().endswith(LINKEDIN_DOMAIN):
        return None
    return _plain_text(message)


def parse_alert(raw: bytes) -> list[AlertJob]:
    """Read the jobs out of one raw email.

    Args:
        raw: The whole message as received.

    Returns:
        The jobs, in the order of the email. Empty if the email is not from LinkedIn or has no
        plain-text part.
    """
    text = alert_text(raw)
    return parse_alert_text(text) if text else []
