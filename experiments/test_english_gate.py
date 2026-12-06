"""Tests for english_gate.py: the experiments use the pipeline's language gate on rows."""

from typing import Any

import pytest
from english_gate import is_english_posting

ENGLISH = (
    "We are looking for an experienced engineer to join our team and build reliable software "
    "for our customers. You will work with a friendly team and write clean, tested code."
)
SPANISH = (
    "Buscamos un consultor con experiencia para unirse a nuestro equipo y trabajar con nuestros "
    "clientes en proyectos de gran tamaño. Ofrecemos un ambiente de trabajo flexible."
)
GERMAN = (
    "Wir suchen einen erfahrenen Entwickler für unser Team, der gemeinsam mit unseren Kunden "
    "zuverlässige Software entwickelt. Wir bieten ein flexibles Arbeitsumfeld und viele Vorteile."
)


def test_an_english_posting_is_kept() -> None:
    """An English posting is kept."""
    assert is_english_posting("Software Engineer", f"<p>{ENGLISH}</p>")


@pytest.mark.parametrize(("title", "text"), [("Consultor SAP", SPANISH), ("Entwickler", GERMAN)])
def test_a_posting_in_another_language_is_dropped(title: str, text: str) -> None:
    """A posting in another language is dropped."""
    assert not is_english_posting(title, f"<p>{text}</p>")


def test_the_html_is_made_plain_before_the_language_is_told() -> None:
    """The html is made plain before the language is told."""
    markup = "<div class='x'><p>" + SPANISH.replace(" ", "</p><p>", 3) + "</p></div>"

    assert not is_english_posting("Consultor", markup)


@pytest.mark.parametrize("empty", [None, "", 5, ["x"], "<p></p>"])
def test_a_posting_with_no_text_to_judge_is_kept(empty: Any) -> None:
    """A posting with no text to judge is kept."""
    assert is_english_posting(None, empty)
