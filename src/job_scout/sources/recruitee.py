"""Parser for a company's own Recruitee job board (`https://{board}.recruitee.com/api/offers/`).

A board lists every job of one company, published by the company itself, so what comes out of
here is the company's own entry for a job, not a middleman's copy. The board answers without a
token. Nothing here searches: the board name comes from a link found earlier.
"""

import re
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import ValidationError

from job_scout.sources.errors import FetchError
from job_scout.sources.http import get_json
from job_scout.sources.models import (
    EmploymentType,
    JobPosting,
    ParseFailure,
    ParseResult,
    WorkMode,
    describe_failure,
)
from job_scout.text import html_to_text

BOARD_URL = "https://{board}.recruitee.com/api/offers/"

# The board name becomes part of a host name, so anything but a plain sub-domain is refused.
_BOARD_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")

# Recruitee's employment codes start with the kind and end with the contract ("fulltime_permanent").
# Only the kind says anything about hours, so only the start is read.
_EMPLOYMENT_KINDS: dict[str, EmploymentType] = {
    "fulltime": "full_time",
    "parttime": "part_time",
    "internship": "internship",
    "freelance": "freelance",
}

# Recruitee writes dates like "2026-12-04 06:13:39 UTC".
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S UTC"


def board_url(board: str) -> str:
    """Return the address of a board's job list.

    Raises:
        ValueError: If `board` is not a plain sub-domain name (letters, digits and hyphens).
    """
    if not _BOARD_NAME.fullmatch(board):
        raise ValueError(f"not a Recruitee board name: {board!r}")
    return BOARD_URL.format(board=board)


def fetch_board(client: httpx.Client, board: str) -> dict[str, Any]:
    """Fetch every offer of one board: one request.

    Args:
        client: The HTTP client to use.
        board: The company's board name, the sub-domain of `recruitee.com`.

    Returns:
        The decoded JSON, ready for `parse_recruitee`.

    Raises:
        ValueError: If `board` is not a plain sub-domain name.
        FetchError: If the request fails or the response is not what we expect.
    """
    payload = get_json(client, board_url(board))
    if not isinstance(payload, dict) or not isinstance(payload.get("offers"), list):
        raise FetchError("bad_response", "Recruitee response has no 'offers' list")
    return payload


def parse_recruitee(payload: dict[str, Any]) -> ParseResult:
    """Turn one board's answer into job postings.

    Args:
        payload: The decoded JSON of one board.

    Returns:
        The postings that could be read, and a failure (with its reason) for each offer that
        could not.

    Raises:
        ValueError: If the payload has no `offers` list: the whole answer is not what we expect.
    """
    offers = payload.get("offers")
    if not isinstance(offers, list):
        raise ValueError("Recruitee response has no 'offers' list")

    postings: list[JobPosting] = []
    failures: list[ParseFailure] = []
    for offer in offers:
        try:
            postings.append(_to_posting(offer))
        except (ValidationError, TypeError, AttributeError) as error:
            failures.append(ParseFailure(raw=offer, reason=describe_failure(error)))
    return ParseResult(postings=postings, failures=failures)


def _to_posting(offer: dict[str, Any]) -> JobPosting:
    return JobPosting(
        company_name=offer.get("company_name"),
        title=offer.get("title"),
        description=_description(offer),
        # The apply form is the link that matters; the job's page is the fallback.
        url=offer.get("careers_apply_url") or offer.get("careers_url"),
        location=_location(offer),
        work_mode=_work_mode(offer),
        employment_type=_employment_type(offer.get("employment_type_code")),
        posted_at=_posted_at(offer.get("published_at")),
        raw=offer,
    )


def _description(offer: dict[str, Any]) -> object:
    """The description and the requirements, which Recruitee keeps apart, as one plain text.

    Anything that is not text is left for validation to reject.
    """
    description = offer.get("description")
    if not isinstance(description, str):
        return description
    requirements = offer.get("requirements")
    parts = [description]
    if isinstance(requirements, str):
        parts.append(requirements)
    return "\n\n".join(text for text in (html_to_text(part) for part in parts) if text)


def _location(offer: dict[str, Any]) -> str | None:
    """The city, or the company's own free-text label when there is no city."""
    for key in ("city", "location"):
        value = offer.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _work_mode(offer: dict[str, Any]) -> WorkMode | None:
    """The work mode, only when exactly one flag is set.

    The flags are not exclusive (a job can allow remote and hybrid at once), so more than one
    cannot be told apart from "unknown" and is left empty.
    """
    modes: list[WorkMode] = [
        mode
        for mode, key in (("remote", "remote"), ("hybrid", "hybrid"), ("onsite", "on_site"))
        if offer.get(key) is True
    ]
    return modes[0] if len(modes) == 1 else None


def _employment_type(code: object) -> EmploymentType | None:
    if not isinstance(code, str):
        return None
    return _EMPLOYMENT_KINDS.get(code.split("_")[0])


def _posted_at(published_at: object) -> datetime | None:
    """Read Recruitee's date, or None if it is missing or not a real date."""
    if not isinstance(published_at, str):
        return None
    try:
        return datetime.strptime(published_at, _DATE_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None
