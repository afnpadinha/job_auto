"""The common shape every source parser produces, whatever the source looks like."""

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError, field_validator

from job_scout.sources.links import clean_link

# These literals mirror the enums in db/schema.sql; the database rejects anything else too.
WorkMode = Literal["onsite", "hybrid", "remote"]
EmploymentType = Literal["full_time", "part_time", "internship", "working_student", "freelance"]

# The minimum for a job to count: company, title and description must not be empty.
RequiredText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class JobPosting(BaseModel):
    """One job, in the same shape for every source. Mirrors the `jobs` columns."""

    model_config = ConfigDict(frozen=True)

    company_name: RequiredText
    title: RequiredText
    description: RequiredText  # plain text with line breaks; any HTML is converted by the parser
    url: str | None = None
    location: str | None = None
    work_mode: WorkMode | None = None
    employment_type: EmploymentType | None = None
    posted_at: datetime | None = None
    raw: dict[str, Any]  # the source's original payload, always kept

    @field_validator("url")
    @classmethod
    def _clean_url(cls, url: str | None) -> str | None:
        """Keep the link without tracking parameters, so one job has one link."""
        return clean_link(url)


@dataclass(frozen=True)
class ParseFailure:
    """A posting that could not be turned into a `JobPosting`."""

    raw: Any
    reason: str


@dataclass(frozen=True)
class ParseResult:
    """What a parser found: the good postings, and the ones it could not read."""

    postings: list[JobPosting]
    failures: list[ParseFailure]


def describe_failure(error: Exception) -> str:
    """Short, readable reason for a posting that could not be read, for `ParseFailure.reason`."""
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
            for problem in error.errors()
        )
    return f"not a valid posting ({type(error).__name__})"
