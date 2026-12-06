"""Pipeline step 3, near-copy rungs: the comparison of two jobs of the same company. Parked.

Exact duplicates are already stopped when a job is saved (see `pipeline/save.py`): the same
link, or the same company, text and place, is the same job, and the database refuses a second
row. What is left for this module is the fuzzy part, to be wired in once the main pipeline is
done and real data shows how many pairs the exact check leaves undecided. It only compares
jobs of the same company, and goes from cheap to expensive:

1. the same location (a missing one never contradicts), then
2. the same description hash, an exact copy, or
3. a near copy: text similarity (`pg_trgm`) above a minimum, the same title and posted
   close in time.

These are pure functions: nothing here reads or writes the database yet. Anything left
undecided stays a separate job. A later step may ask an LLM about those.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

# Starting values, to tune with real data (see docs/on_going.md).
SIMILARITY_MINIMUM = 0.8
TIME_WINDOW = timedelta(days=14)

_NOT_WORD = re.compile(r"[\W_]+")
# "(m/f/d)", "[w/m/x]": gender tags and the like, not part of the job's name.
_BRACKETED = re.compile(r"\([^)]*\)|\[[^\]]*\]")


@dataclass(frozen=True)
class JobFacts:
    """What the ladder compares between two jobs of the same company.

    Attributes:
        description_hash: See `description_hash`.
        title: The job title, if there is one.
        location: The location as the source wrote it, if there is one.
        seen_at: When it was posted, or when we found it if the source gives no date.
    """

    description_hash: str
    title: str | None
    location: str | None
    seen_at: datetime


@dataclass(frozen=True)
class Candidate:
    """An original of the same company that a new job may duplicate."""

    job_id: int
    facts: JobFacts
    similarity: float


def _words(text: str) -> str:
    """Lowercase text with punctuation and spacing reduced to single spaces."""
    return _NOT_WORD.sub(" ", text.lower()).strip()


def description_hash(description: str) -> str:
    """Return a fingerprint of a description that ignores case, punctuation and spacing.

    Two boards that publish the same text with different punctuation or line breaks give
    the same hash.
    """
    return hashlib.sha256(_words(description).encode()).hexdigest()


def same_location(first: str | None, second: str | None) -> bool:
    """Whether two locations can be the same place. A missing location never contradicts.

    "Berlin" and "Berlin, Germany" are the same place: one starts with the other, word for
    word. "York" and "New York" are not.
    """
    a, b = _words(first or ""), _words(second or "")
    if not a or not b:
        return True
    return f"{a} ".startswith(f"{b} ") or f"{b} ".startswith(f"{a} ")


def same_title(first: str | None, second: str | None) -> bool:
    """Whether two titles are the same once case, punctuation and "(m/f/d)" tags are ignored.

    Strict on purpose: "Senior Python Developer" and "Python Developer" are different jobs.
    """
    if not first or not second:
        return False
    a, b = _words(_BRACKETED.sub(" ", first)), _words(_BRACKETED.sub(" ", second))
    return bool(a) and a == b


def is_duplicate(new: JobFacts, other: Candidate) -> bool:
    """Run the ladder for a new job against one original of the same company."""
    if not same_location(new.location, other.facts.location):
        return False
    if new.description_hash == other.facts.description_hash:
        return True
    return (
        other.similarity >= SIMILARITY_MINIMUM
        and same_title(new.title, other.facts.title)
        and abs(new.seen_at - other.facts.seen_at) <= TIME_WINDOW
    )


def find_original(new: JobFacts, candidates: list[Candidate]) -> int | None:
    """Return the id of the original that the new job duplicates, if any.

    When several match, the most similar text wins, then the lowest id, so the answer
    does not depend on the order of the list.
    """
    matches = [candidate for candidate in candidates if is_duplicate(new, candidate)]
    if not matches:
        return None
    return min(matches, key=lambda candidate: (-candidate.similarity, candidate.job_id)).job_id
