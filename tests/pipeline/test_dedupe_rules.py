"""The dedupe ladder as plain logic: no database, the similarity score is given."""

from datetime import UTC, datetime, timedelta

import pytest

from job_scout.pipeline.dedupe import (
    SIMILARITY_MINIMUM,
    TIME_WINDOW,
    Candidate,
    JobFacts,
    find_original,
    is_duplicate,
    same_location,
    same_title,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def facts(
    hash_: str = "h1",
    title: str | None = "Python Developer",
    location: str | None = "Berlin",
    seen_at: datetime = NOW,
) -> JobFacts:
    return JobFacts(description_hash=hash_, title=title, location=location, seen_at=seen_at)


def candidate(job_id: int = 1, similarity: float = 0.0, **changes: object) -> Candidate:
    return Candidate(job_id, facts(**changes), similarity)  # type: ignore[arg-type]


# ---- locations -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Berlin", "Berlin"),
        ("berlin", "BERLIN "),
        ("Berlin", "Berlin, Germany"),
        ("Berlin, Germany", "Berlin"),
        (None, "Berlin"),
        ("Berlin", None),
        (None, None),
        ("", "Berlin"),
        ("-", "Berlin"),  # nothing but punctuation says nothing
    ],
)
def test_locations_that_can_be_the_same_place(first: str | None, second: str | None) -> None:
    assert same_location(first, second)


@pytest.mark.parametrize(
    ("first", "second"),
    [("Berlin", "Amsterdam"), ("Berlin", "Berlinale"), ("New York", "York"), ("Munich", "Berlin")],
)
def test_locations_that_cannot_be_the_same_place(first: str, second: str) -> None:
    assert not same_location(first, second)


# ---- titles ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Python Developer", "python developer"),
        ("Python Developer (m/f/d)", "Python Developer"),
        ("Python Developer [w/m/x]", "Python Developer (m/w/d)"),
        ("Python-Developer", "Python Developer"),
    ],
)
def test_titles_that_match(first: str, second: str) -> None:
    assert same_title(first, second)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Python Developer", "Senior Python Developer"),
        ("Python Developer", "Data Engineer"),
        (None, "Python Developer"),
        ("Python Developer", None),
        (None, None),
        ("(m/f/d)", "(w/m/x)"),  # nothing left once the tags are removed
    ],
)
def test_titles_that_do_not_match(first: str | None, second: str | None) -> None:
    assert not same_title(first, second)


# ---- the ladder ------------------------------------------------------------------------------


def test_an_exact_copy_is_a_duplicate_whatever_the_title_and_date() -> None:
    new = facts(title="Something else", seen_at=NOW + timedelta(days=90))
    assert is_duplicate(new, candidate(similarity=0.0))


def test_an_exact_copy_in_another_city_is_not_a_duplicate() -> None:
    assert not is_duplicate(facts(location="Amsterdam"), candidate())


def test_a_near_copy_at_the_minimum_similarity_is_a_duplicate() -> None:
    assert is_duplicate(facts("h2"), candidate(similarity=SIMILARITY_MINIMUM))


def test_a_near_copy_just_below_the_minimum_is_not() -> None:
    assert not is_duplicate(facts("h2"), candidate(similarity=SIMILARITY_MINIMUM - 0.01))


def test_a_near_copy_exactly_at_the_end_of_the_window_is_a_duplicate() -> None:
    other = candidate(similarity=0.9, seen_at=NOW - TIME_WINDOW)
    assert is_duplicate(facts("h2"), other)


def test_a_near_copy_just_after_the_window_is_not() -> None:
    other = candidate(similarity=0.9, seen_at=NOW - TIME_WINDOW - timedelta(seconds=1))
    assert not is_duplicate(facts("h2"), other)


def test_the_window_counts_in_both_directions() -> None:
    later = candidate(similarity=0.9, seen_at=NOW + TIME_WINDOW + timedelta(seconds=1))
    assert not is_duplicate(facts("h2"), later)


def test_a_near_copy_with_another_title_is_not_a_duplicate() -> None:
    assert not is_duplicate(facts("h2", title="Data Engineer"), candidate(similarity=0.9))


def test_a_near_copy_with_an_unknown_location_is_a_duplicate() -> None:
    assert is_duplicate(facts("h2", location=None), candidate(similarity=0.9))


def test_nothing_in_common_is_not_a_duplicate() -> None:
    assert not is_duplicate(facts("h2"), candidate(similarity=0.1))


# ---- choosing the original -------------------------------------------------------------------


def test_no_candidates_means_no_original() -> None:
    assert find_original(facts(), []) is None


def test_the_most_similar_match_wins() -> None:
    candidates = [
        candidate(1, similarity=0.85, hash_="a"),
        candidate(2, similarity=0.95, hash_="b"),
        candidate(3, similarity=0.5, hash_="c"),
    ]
    assert find_original(facts("new"), candidates) == 2


def test_on_a_tie_the_lowest_id_wins_whatever_the_order() -> None:
    candidates = [
        candidate(7, similarity=0.9, hash_="a"),
        candidate(3, similarity=0.9, hash_="b"),
    ]
    assert find_original(facts("new"), candidates) == 3
    assert find_original(facts("new"), candidates[::-1]) == 3


def test_an_exact_copy_beats_a_less_similar_near_copy() -> None:
    candidates = [candidate(1, similarity=0.9, hash_="a"), candidate(2, similarity=1.0)]
    assert find_original(facts("h1"), candidates) == 2
