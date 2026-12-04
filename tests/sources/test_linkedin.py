"""Tests for the LinkedIn alert parser, on made-up emails in the real layout."""

import logging
from email.message import EmailMessage

from job_scout.sources.linkedin import AlertJob, parse_alert, parse_alert_text

# Same shape as a real alert: a header line, blocks of title / company / city, optional badge
# lines, `View job:`, a long link line and whitespace-only lines between blocks. Made up.
TRACKING = "A" * 60 + "%3D%3D&"
ALERT_TEXT = f"""Your job alert for Data Engineer in Germany
Data Engineer (m/f/d)
Acme GmbH
Berlin

This company is actively hiring
View job: https://www.linkedin.com/comm/jobs/view/1000000001/?trackingId={TRACKING}

https://www.linkedin.com/comm/jobs/view/1000000001/?alertAction={"x" * 80}


Backend Engineer – Python (m/f/x)
Globex – Part of Globex Group
Hamburg

4 school alumni
Apply with resume & profile
View job: https://www.linkedin.com/comm/jobs/view/1000000002/?trackingId={TRACKING}

Data Analyst
Initech
Munich

View job: https://www.linkedin.com/comm/jobs/view/1000000003/?trackingId={TRACKING}
"""


def _email(text: str | None, sender: str = "LinkedIn Job Alerts <jobalerts@linkedin.com>") -> bytes:
    message = EmailMessage()
    message["From"] = sender
    message["Subject"] = "Data Engineer at Acme GmbH"
    if text is not None:
        message.set_content(text, cte="quoted-printable")
        message.add_alternative("<html><body>html only</body></html>", subtype="html")
    else:
        message.set_content("<html><body>html only</body></html>", subtype="html")
    return message.as_bytes()


def test_reads_every_block_with_title_company_and_city() -> None:
    """Three jobs, each with the right three lines, whatever sits between the blocks."""
    assert parse_alert(_email(ALERT_TEXT)) == [
        AlertJob("1000000001", "Data Engineer (m/f/d)", "Acme GmbH", "Berlin"),
        AlertJob(
            "1000000002",
            "Backend Engineer – Python (m/f/x)",
            "Globex – Part of Globex Group",
            "Hamburg",
        ),
        AlertJob("1000000003", "Data Analyst", "Initech", "Munich"),
    ]


def test_the_header_line_is_not_taken_for_a_title() -> None:
    """The first block sits right under the 'Your job alert' line; that line is never used."""
    first = parse_alert_text(ALERT_TEXT)[0]
    assert first.title == "Data Engineer (m/f/d)"


def test_badge_lines_do_not_shift_the_block() -> None:
    """No badge, one badge and two badges all leave title, company and city unchanged."""
    jobs = {job.linkedin_job_id: job for job in parse_alert_text(ALERT_TEXT)}
    assert jobs["1000000001"].city == "Berlin"  # one badge
    assert jobs["1000000002"].city == "Hamburg"  # two badges
    assert jobs["1000000003"].city == "Munich"  # none


def test_the_job_id_ignores_the_tracking_part() -> None:
    """Only the digits after /jobs/view/ count, so the same job gets the same id every time."""
    one = parse_alert_text(
        "T\nC\nX\n\nView job: https://www.linkedin.com/comm/jobs/view/42/?trackingId=aaa"
    )
    two = parse_alert_text(
        "T\nC\nX\n\nView job: https://www.linkedin.com/comm/jobs/view/42/?trackingId=bbb"
    )
    assert one == two and one[0].linkedin_job_id == "42"


def test_an_email_from_someone_else_is_ignored() -> None:
    """Only LinkedIn's own address counts."""
    assert parse_alert(_email(ALERT_TEXT, sender="Someone <person@example.com>")) == []
    assert parse_alert(_email(ALERT_TEXT, sender="x@notlinkedin.com.example.org")) == []


def test_an_email_without_a_plain_text_part_gives_nothing() -> None:
    """HTML-only mail is not guessed at."""
    assert parse_alert(_email(None)) == []


def test_a_link_without_a_job_id_is_skipped_and_logged(caplog) -> None:
    """A 'View job' line we cannot identify is skipped, with a warning."""
    with caplog.at_level(logging.WARNING):
        jobs = parse_alert_text("T\nC\nX\n\nView job: https://www.linkedin.com/comm/something/?x=1")
    assert jobs == []
    assert "no job id" in caplog.text


def test_a_block_that_is_too_short_is_skipped_and_logged(caplog) -> None:
    """Two lines above the link are not a title, company and city: skip, never guess."""
    with caplog.at_level(logging.WARNING):
        jobs = parse_alert_text(
            "Company\nCity\n\nView job: https://www.linkedin.com/comm/jobs/view/7/?t=1"
        )
    assert jobs == []
    assert "7" in caplog.text


def test_a_block_that_holds_a_link_is_skipped() -> None:
    """If the lines above are links, the layout changed, so nothing is returned."""
    text = "https://a.example/x\nhttps://b.example/y\nhttps://c.example/z\n\nView job: https://www.linkedin.com/comm/jobs/view/8/"
    assert parse_alert_text(text) == []


def test_a_blank_line_made_of_non_breaking_spaces_still_ends_the_block() -> None:
    """Mail clients pad blank lines with non-breaking spaces; they must count as blank."""
    text = "Data Engineer\nAcme GmbH\nBerlin\n\u00a0\u00a0\nView job: https://www.linkedin.com/comm/jobs/view/5/?t=1"
    assert parse_alert_text(text) == [AlertJob("5", "Data Engineer", "Acme GmbH", "Berlin")]


# The second layout: no blank line between the block and `View job:`, a rule line between
# blocks, and sometimes one badge line under the city. Made up, same shape as real alerts.
RULE = "-" * 57
FLAT_TEXT = f"""Your job alert for Engineer in Austria
9 new jobs match your preferences.

Data Engineer (m/f/d)
Acme GmbH
Berlin, Germany
View job: https://www.linkedin.com/comm/jobs/view/2000000001/?trackingId={TRACKING}

{RULE}

Backend Engineer
Globex
Hamburg
Apply with resume & profile
View job: https://www.linkedin.com/comm/jobs/view/2000000002/?trackingId={TRACKING}

{RULE}

Data Analyst
Initech
Munich
View job: https://www.linkedin.com/comm/jobs/view/2000000003/?trackingId={TRACKING}
"""


def test_a_block_right_above_the_link_is_read_with_or_without_a_badge() -> None:
    """Title, company and city come from the paragraph above the link, ignoring one badge."""
    assert parse_alert_text(FLAT_TEXT) == [
        AlertJob("2000000001", "Data Engineer (m/f/d)", "Acme GmbH", "Berlin, Germany"),
        AlertJob("2000000002", "Backend Engineer", "Globex", "Hamburg"),
        AlertJob("2000000003", "Data Analyst", "Initech", "Munich"),
    ]


def test_the_heading_directly_above_a_block_is_not_part_of_it() -> None:
    """With no blank line after the heading, the heading must not shift the block."""
    text = (
        "Your job alert for Engineer\nData Engineer\nAcme GmbH\nBerlin\n"
        "View job: https://www.linkedin.com/comm/jobs/view/3/?t=1"
    )
    assert parse_alert_text(text) == [AlertJob("3", "Data Engineer", "Acme GmbH", "Berlin")]


def test_a_rule_line_is_never_taken_for_a_block_line() -> None:
    """A row of dashes above the link means the block is missing, so nothing is returned."""
    text = f"{RULE}\nAcme GmbH\nBerlin\nView job: https://www.linkedin.com/comm/jobs/view/4/?t=1"
    assert parse_alert_text(text) == []


def test_a_paragraph_that_is_too_long_is_skipped() -> None:
    """Five lines above the link are not a block plus one badge: skip rather than guess."""
    text = "A\nB\nC\nD\nE\nView job: https://www.linkedin.com/comm/jobs/view/6/?t=1"
    assert parse_alert_text(text) == []
