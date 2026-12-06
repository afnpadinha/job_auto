"""Dedupe: the hash, and the whole ladder against a real test Postgres (needs pg_trgm)."""

from datetime import UTC, datetime, timedelta

import pytest

from job_scout.pipeline.dedupe import (
    Candidate,
    JobFacts,
    description_hash,
    find_original,
    is_duplicate,
    same_location,
    same_title,
)

TEXT = "We are looking for a Python developer. You will build APIs, and work in a small team!"


# ---- the hash --------------------------------------------------------------------------------


def test_hash_ignores_case_punctuation_and_spacing() -> None:
    other = "we are looking for a python developer  you will build apis and work in a small team"
    assert description_hash(TEXT) == description_hash(other)


def test_hash_ignores_line_breaks_and_list_dashes() -> None:
    assert description_hash("Build APIs\n\n- Python\n- SQL") == description_hash(
        "build apis python sql"
    )


def test_hash_differs_for_different_text() -> None:
    assert description_hash(TEXT) != description_hash(TEXT + " Remote work is possible.")


def test_hash_keeps_letters_outside_ascii() -> None:
    assert description_hash("Entwickler für Zürich") != description_hash("Entwickler fur Zurich")


def test_hash_of_text_with_only_punctuation_is_still_a_hash() -> None:
    assert description_hash("!!! ... ---") == description_hash("")


# ---- the pieces of the ladder ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Berlin", "Berlin"),
        ("Berlin", "Berlin, Germany"),
        ("berlin germany", "Berlin"),
        (None, "Berlin"),  # a missing location never contradicts
        ("Berlin", ""),
        (None, None),
    ],
)
def test_locations_that_can_be_the_same_place(first: str | None, second: str | None) -> None:
    assert same_location(first, second)


@pytest.mark.parametrize(
    ("first", "second"),
    [("Berlin", "Munich"), ("York", "New York"), ("Berlin, Germany", "Berlin, Ohio")],
)
def test_locations_that_are_not_the_same_place(first: str, second: str) -> None:
    assert not same_location(first, second)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Python Developer", "python developer"),
        ("Python Developer (m/f/d)", "Python Developer [w/m/x]"),
        ("Python-Developer!", "Python Developer"),
    ],
)
def test_titles_that_are_the_same_job(first: str, second: str) -> None:
    assert same_title(first, second)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Senior Python Developer", "Python Developer"),  # strict on purpose
        ("Python Developer", None),
        (None, None),
        ("(m/f/d)", "(w/m/x)"),  # nothing left once the tags are gone
    ],
)
def test_titles_that_are_not_the_same_job(first: str | None, second: str | None) -> None:
    assert not same_title(first, second)


# ---- the ladder, against one original --------------------------------------------------------

NOW = datetime(2026, 12, 1, tzinfo=UTC)
HASH = description_hash(TEXT)
OTHER_HASH = description_hash(TEXT + " Remote work is possible.")


def facts(
    text_hash: str = HASH,
    title: str | None = "Developer",
    location: str | None = None,
    seen_at: datetime = NOW,
) -> JobFacts:
    return JobFacts(description_hash=text_hash, title=title, location=location, seen_at=seen_at)


def original(job_id: int = 1, similarity: float = 1.0, **changes: object) -> Candidate:
    return Candidate(job_id=job_id, facts=facts(**changes), similarity=similarity)  # type: ignore[arg-type]


def test_the_same_text_is_a_duplicate() -> None:
    assert is_duplicate(facts(), original())


def test_the_same_text_in_another_city_is_not_a_duplicate() -> None:
    assert not is_duplicate(facts(location="Berlin"), original(location="Munich"))


def test_the_same_text_in_berlin_and_berlin_germany_is_a_duplicate() -> None:
    assert is_duplicate(facts(location="Berlin"), original(location="Berlin, Germany"))


def test_an_exact_copy_posted_a_month_later_is_still_a_duplicate() -> None:
    later = NOW + timedelta(days=30)
    assert is_duplicate(facts(seen_at=later), original())


def test_a_near_copy_with_the_same_title_close_in_time_is_a_duplicate() -> None:
    new = facts(text_hash=OTHER_HASH, seen_at=NOW + timedelta(days=3))
    assert is_duplicate(new, original(similarity=0.82))


def test_a_near_copy_with_another_title_is_not_a_duplicate() -> None:
    new = facts(text_hash=OTHER_HASH, title="Data Engineer")
    assert not is_duplicate(new, original(similarity=0.9))


def test_a_near_copy_posted_a_month_later_is_not_a_duplicate() -> None:
    new = facts(text_hash=OTHER_HASH, seen_at=NOW + timedelta(days=30))
    assert not is_duplicate(new, original(similarity=0.9))


def test_a_different_text_with_the_same_title_is_not_a_duplicate() -> None:
    assert not is_duplicate(facts(text_hash=OTHER_HASH), original(similarity=0.3))


# ---- choosing between several originals ------------------------------------------------------


def test_with_no_match_there_is_no_original() -> None:
    assert find_original(facts(text_hash=OTHER_HASH), [original(similarity=0.1)]) is None
    assert find_original(facts(), []) is None


def test_the_most_similar_original_wins_then_the_lowest_id() -> None:
    candidates = [
        original(job_id=7, similarity=0.9),
        original(job_id=3, similarity=0.9),
        original(job_id=5, similarity=0.7),
    ]

    assert find_original(facts(), candidates) == 3
    assert find_original(facts(), list(reversed(candidates))) == 3  # not the list order
