"""Parser for the Arbeitnow job board API (https://www.arbeitnow.com/api/job-board-api).

Arbeitnow asks for a link back to their site when its jobs are shown.
"""

from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import ValidationError

from job_scout.sources.errors import FetchError
from job_scout.sources.http import get_json
from job_scout.sources.models import EmploymentType, JobPosting, ParseFailure, ParseResult
from job_scout.text import html_to_text

# Only labels that clearly name an employment type. Arbeitnow mixes German, English and
# French here, and many labels are about seniority or contract length, not hours, so
# those are left empty on purpose and can be filled by the LLM later.
_EMPLOYMENT_TYPES: dict[str, EmploymentType] = {
    "full time": "full_time",
    "full-time": "full_time",
    "fulltime permanent": "full_time",
    "full-time permanent": "full_time",
    "fulltime fixed term": "full_time",
    "full-time fixed-term": "full_time",
    "part time": "part_time",
    "teilzeitbeschäftigung": "part_time",
    "internship": "internship",
    "praktikum": "internship",
    "praktikumsvertrag": "internship",
    "working student": "working_student",
    "werkstudent": "working_student",
    "working student (werkstudent)": "working_student",
    "freelance": "freelance",
    "freelancer": "freelance",
    "freiberufler / selbstständiger": "freelance",
    "auto-entrepreneur/indépendant": "freelance",
}


def fetch_page(client: httpx.Client, url: str, page: int = 1) -> dict[str, Any]:
    """Fetch one page of the Arbeitnow API (300 postings, newest first).

    Args:
        client: The HTTP client to use.
        url: The API address, from the source's `base_url`.
        page: The page number, starting at 1.

    Returns:
        The decoded JSON, ready for `parse_arbeitnow`.

    Raises:
        FetchError: If the request fails or the response is not what we expect.
    """
    payload = get_json(client, url, params={"page": page})
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise FetchError("bad_response", "Arbeitnow response has no 'data' list")
    return payload


def parse_arbeitnow(payload: dict[str, Any]) -> ParseResult:
    """Turn one page of the Arbeitnow API response into job postings.

    Args:
        payload: The decoded JSON of one page.

    Returns:
        The postings that could be read, and a failure (with its reason) for each
        one that could not.

    Raises:
        ValueError: If the payload has no `data` list. That means the whole
            response is not what we expect, not just one posting.
    """
    items = payload.get("data")
    if not isinstance(items, list):
        raise ValueError("Arbeitnow response has no 'data' list")

    postings: list[JobPosting] = []
    failures: list[ParseFailure] = []
    for item in items:
        try:
            postings.append(_to_posting(item))
        except (ValidationError, TypeError, AttributeError) as error:
            failures.append(ParseFailure(raw=item, reason=_describe(error)))
    return ParseResult(postings=postings, failures=failures)


def _to_posting(item: dict[str, Any]) -> JobPosting:
    return JobPosting(
        company_name=item.get("company_name"),
        title=item.get("title"),
        description=_description(item.get("description")),
        url=item.get("url"),
        location=(item.get("location") or "").strip() or None,
        # `remote: false` does not say onsite or hybrid, so only `true` is used.
        work_mode="remote" if item.get("remote") is True else None,
        employment_type=_employment_type(item.get("job_types") or []),
        posted_at=_posted_at(item.get("created_at")),
        raw=item,
    )


def _description(markup: object) -> object:
    """Convert the HTML description to plain text; anything else is left for validation."""
    return html_to_text(markup) if isinstance(markup, str) else markup


def _employment_type(job_types: list[str]) -> EmploymentType | None:
    """Return the employment type if the labels agree on exactly one, else None."""
    found = {
        _EMPLOYMENT_TYPES[label.strip().lower()]
        for label in job_types
        if isinstance(label, str) and label.strip().lower() in _EMPLOYMENT_TYPES
    }
    return found.pop() if len(found) == 1 else None


def _posted_at(created_at: object) -> datetime | None:
    """Read Arbeitnow's Unix timestamp, or None if it is missing or cannot be a real date.

    A bad date must not cost us a valid posting (nor the rest of the page), so it becomes
    None. `bool` is an `int` in Python, so it is ruled out by hand.
    """
    if not isinstance(created_at, int) or isinstance(created_at, bool):
        return None
    try:
        return datetime.fromtimestamp(created_at, tz=UTC)
    except (OverflowError, OSError, ValueError):  # which one depends on how far out of range
        return None


def _describe(error: Exception) -> str:
    """Short, readable reason for a posting that could not be read."""
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
            for problem in error.errors()
        )
    return f"not a valid posting ({type(error).__name__})"
