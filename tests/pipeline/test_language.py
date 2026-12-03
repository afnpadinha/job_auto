import json
from pathlib import Path

from job_scout.pipeline.language import (
    ENGLISH_SHARE_MINIMUM,
    english_share,
    is_english,
    keep_english,
)
from job_scout.sources.arbeitnow import parse_arbeitnow
from job_scout.sources.models import JobPosting

SAMPLE_FILE = Path(__file__).parent.parent / "fixtures" / "arbeitnow_sample.json"

GERMAN_TEXT = (
    "Wir suchen einen erfahrenen Softwareentwickler für unser Team in Berlin. "
    "Du entwickelst moderne Webanwendungen und arbeitest eng mit den Kollegen zusammen. "
    "Wir bieten dir ein flexibles Arbeitsmodell, regelmäßige Weiterbildungen und ein "
    "freundliches Umfeld. Bitte sende uns deine vollständigen Bewerbungsunterlagen."
)
ENGLISH_TEXT = (
    "We are looking for an experienced software engineer to join our team in Berlin. "
    "You will build modern web applications and work closely with your colleagues. "
    "We offer a flexible work model, regular training and a friendly environment. "
    "Please send us your complete application documents."
)
FRENCH_TEXT = (
    "Nous recherchons un ingénieur logiciel expérimenté pour rejoindre notre équipe à Paris. "
    "Vous développerez des applications web modernes et travaillerez en étroite collaboration "
    "avec vos collègues. Nous proposons un modèle de travail flexible, des formations "
    "régulières et un environnement convivial. Merci de nous envoyer votre dossier complet."
)


def posting(title: str, description: str) -> JobPosting:
    return JobPosting(company_name="Acme", title=title, description=description, raw={})


def test_english_text_has_a_high_share() -> None:
    share = english_share(ENGLISH_TEXT)
    assert share is not None
    # the detector can label a stray word (here probably "Berlin") as another language
    assert share >= ENGLISH_SHARE_MINIMUM


def test_german_text_has_a_low_share() -> None:
    share = english_share(GERMAN_TEXT)
    assert share is not None
    assert share < 0.1


def test_french_text_has_a_low_share() -> None:
    share = english_share(FRENCH_TEXT)
    assert share is not None
    assert share < 0.1


def test_a_mixed_text_gets_a_share_in_between() -> None:
    share = english_share(f"{ENGLISH_TEXT} {GERMAN_TEXT}")
    assert share is not None
    assert 0.1 < share < ENGLISH_SHARE_MINIMUM


def test_text_with_no_letters_has_no_share() -> None:
    assert english_share("") is None
    assert english_share("123 456 !!!") is None


def test_an_english_posting_is_kept() -> None:
    assert is_english(posting("Software Engineer", ENGLISH_TEXT))


def test_a_german_posting_is_not_english() -> None:
    assert not is_english(posting("Softwareentwickler (m/w/d)", GERMAN_TEXT))


def test_a_french_posting_is_not_english() -> None:
    assert not is_english(posting("Ingénieur logiciel (H/F)", FRENCH_TEXT))


def test_a_little_german_in_an_english_posting_is_kept() -> None:
    footer = "Wir freuen uns auf deine Bewerbung."
    description = f"{ENGLISH_TEXT} {ENGLISH_TEXT} {footer}"
    assert is_english(posting("Software Engineer (m/w/d)", description))


def test_a_posting_with_no_detectable_language_is_kept() -> None:
    # a posting is only rejected with evidence
    assert is_english(posting("2024", "123 456 789"))


def test_a_mixed_posting_is_dropped() -> None:
    assert not is_english(posting("Engineer", f"{ENGLISH_TEXT} {GERMAN_TEXT}"))


def test_keep_english_separates_the_two_kinds() -> None:
    english = posting("Software Engineer", ENGLISH_TEXT)
    german = posting("Softwareentwickler", GERMAN_TEXT)
    french = posting("Ingénieur logiciel", FRENCH_TEXT)

    kept, dropped = keep_english([german, english, french])

    assert kept == [english]
    assert dropped == [german, french]


def test_on_the_real_sample_only_english_postings_are_kept() -> None:
    postings = parse_arbeitnow(json.loads(SAMPLE_FILE.read_text())).postings

    kept, dropped = keep_english(postings)

    assert [p.title for p in kept] == [
        "Solutions Architect - EMEA",
        "Technical Project Manager",
        "Senior International FSQA Manager - Convenience (all genders)",
    ]
    assert len(dropped) == 4
    assert "UI-Entwickler (m/w/d)" in {p.title for p in dropped}
