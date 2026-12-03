"""Language gate: only postings written in English enter the pipeline."""

from functools import cache

from lingua import Language, LanguageDetector, LanguageDetectorBuilder

from job_scout.sources.models import JobPosting

# A posting is kept when at least this share of its text is English. The detector is
# noisy on short English text full of words that look like other languages: a plain
# English paragraph scored 0.69, with "modern web applications" labelled German. A
# wrongly dropped English job is invisible, while a wrongly kept mixed one is still
# caught later by the classifier, so this leans towards keeping. On a real page,
# English postings scored 0.74 or more and no posting fell between 0.4 and 0.74.
ENGLISH_SHARE_MINIMUM = 0.5


@cache
def _detector() -> LanguageDetector:
    # Only these six, not all languages: with all of them, English text is spread over
    # many languages (scoring ~0.66 English) and detection is about 7x slower.
    return LanguageDetectorBuilder.from_languages(
        Language.GERMAN,
        Language.ENGLISH,
        Language.FRENCH,
        Language.DUTCH,
        Language.SPANISH,
        Language.ITALIAN,
    ).build()


def english_share(text: str) -> float | None:
    """Return the share of the text written in English, from 0.0 to 1.0.

    The text is split into stretches by language, so a posting that is part English
    and part German gets a share in between.

    Returns:
        The share, or None if no language could be detected at all.
    """
    stretches = _detector().detect_multiple_languages_of(text)
    total = sum(s.end_index - s.start_index for s in stretches)
    if total == 0:
        return None
    english = sum(s.end_index - s.start_index for s in stretches if s.language == Language.ENGLISH)
    return english / total


def is_english(posting: JobPosting) -> bool:
    """Return True if the posting is written in English, or its language is unclear.

    A posting is only rejected with evidence, so a text with no detectable language
    is kept. The description is already plain text (see `JobPosting`).
    """
    share = english_share(f"{posting.title}. {posting.description}")
    return share is None or share >= ENGLISH_SHARE_MINIMUM


def keep_english(postings: list[JobPosting]) -> tuple[list[JobPosting], list[JobPosting]]:
    """Split postings into those to keep (English) and those to drop (anything else)."""
    kept: list[JobPosting] = []
    dropped: list[JobPosting] = []
    for posting in postings:
        (kept if is_english(posting) else dropped).append(posting)
    return kept, dropped
