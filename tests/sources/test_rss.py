from datetime import UTC, datetime
from pathlib import Path

import pytest

from job_scout.sources.errors import FetchError
from job_scout.sources.rss import parse_rss

FIXTURE = Path(__file__).parents[1] / "fixtures" / "funding_feed.xml"


def test_funding_feed_keeps_valid_articles_and_reports_bad_items() -> None:
    result = parse_rss(FIXTURE.read_bytes())

    assert [article.source_item_id for article in result.articles] == [
        "funding-101",
        "https://funding.example/lumen-labs",
        "https://funding.example/river-energy",
    ]
    alpine, lumen, river = result.articles
    assert alpine.url == "https://funding.example/alpine-robotics?edition=eu&lang=en"
    assert alpine.title == "Alpine Robotics raises €5 million"
    assert alpine.summary == "A seed round led by Example Ventures.\n\nHiring in Vienna & Graz."
    assert alpine.published_at == datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
    assert "Alpine Robotics is hiring." in alpine.raw
    assert lumen.title is None
    assert lumen.summary == "Lumen Labs sichert sich eine Finanzierung."
    assert lumen.published_at is None
    assert river.url == "https://funding.example/river-energy"
    assert river.summary is None
    assert len(result.failures) == 1
    assert "Unlinked funding announcement" in result.failures[0].raw
    assert result.failures[0].reason == "RSS item has no valid article URL"


def test_changed_article_url_and_title_keep_the_same_feed_id() -> None:
    feed = FIXTURE.read_bytes()
    before = parse_rss(feed).articles[0]
    changed = feed.replace(b"edition=eu", b"edition=global").replace(b"raises", b"has raised")
    after = parse_rss(changed).articles[0]

    assert before.source_item_id == after.source_item_id
    assert before.url != after.url
    assert before.title != after.title


def test_rss_honors_the_xml_encoding() -> None:
    feed = """<?xml version="1.0" encoding="ISO-8859-1"?>
    <rss version="2.0"><channel><item>
    <title>Neue Finanzierung aus Österreich</title><link>https://funding.example/new</link>
    </item></channel></rss>"""
    assert parse_rss(feed.encode("iso-8859-1")).articles[0].title == (
        "Neue Finanzierung aus Österreich"
    )


def test_missing_title_and_description_are_reported() -> None:
    result = parse_rss(
        b"<rss><channel><item><link>https://funding.example/new</link></item></channel></rss>"
    )

    assert result.articles == []
    assert result.failures[0].reason == "RSS item has no title or description"


@pytest.mark.parametrize("link", ["javascript:alert(1)", "https://", "https://[broken"])
def test_invalid_article_links_are_reported(link: str) -> None:
    result = parse_rss(
        f"<rss><channel><item><title>News</title><link>{link}</link></item></channel></rss>".encode()
    )

    assert result.articles == []
    assert result.failures[0].reason == "RSS item has no valid article URL"


@pytest.mark.parametrize(
    "payload",
    [
        b"<rss><channel>",
        b"<html><body>Service unavailable</body></html>",
        b"<rss/>",
        b'<?xml version="1.0" encoding="unknown"?><rss><channel/></rss>',
        b'<?xml version="1.0" encoding="Shift_JIS"?><rss><channel/></rss>',
        b'<!DOCTYPE rss [<!ENTITY title "Fundraising">]><rss><channel>&title;</channel></rss>',
    ],
)
def test_invalid_feed_is_a_bad_response(payload: bytes) -> None:
    with pytest.raises(FetchError) as error:
        parse_rss(payload)

    assert error.value.error_type == "bad_response"


def test_empty_channel_is_valid() -> None:
    result = parse_rss(b'<rss version="2.0"><channel/></rss>')

    assert result.articles == []
    assert result.failures == []
