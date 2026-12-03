"""Read funding articles from RSS feeds for later lead extraction."""

from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

from job_scout.sources.errors import FetchError
from job_scout.sources.models import ParseFailure
from job_scout.text import html_to_text


@dataclass(frozen=True)
class RssArticle:
    """Keep the original item and the fields needed to identify and read the article."""

    source_item_id: str
    url: str
    title: str | None
    summary: str | None
    published_at: datetime | None
    raw: str


@dataclass(frozen=True)
class RssParseResult:
    """The first valid item for each feed ID and any unreadable items."""

    articles: list[RssArticle]
    failures: list[ParseFailure]


class _FeedTreeBuilder(ET.TreeBuilder):
    def doctype(self, name: str, public_id: str | None, system_id: str | None) -> None:
        # A feed has no need to declare entities.
        raise FetchError("bad_response", "RSS feed contains a document type declaration")


def parse_rss(payload: bytes) -> RssParseResult:
    """Parse RSS 2.0 feed bytes, retaining the feed's order and honoring its XML encoding.

    IDs are scoped to one feed. Use the GUID when supplied and the article URL otherwise.
    An invalid item is reported separately so the remaining articles can still be read.

    Raises:
        FetchError: The document could not be read as an RSS feed.
    """
    try:
        root = ET.fromstring(payload, parser=ET.XMLParser(target=_FeedTreeBuilder()))
    except (ET.ParseError, LookupError, ValueError) as error:
        raise FetchError("bad_response", f"Invalid RSS XML: {error}") from error
    channel = root.find("channel") if root.tag == "rss" else None
    if channel is None:
        raise FetchError("bad_response", "RSS feed has no channel")

    articles: dict[str, RssArticle] = {}
    failures: list[ParseFailure] = []
    for item in channel.findall("item"):
        raw = ET.tostring(item, encoding="unicode").strip()
        try:
            article = _to_article(item, raw)
        except ValueError as error:
            failures.append(ParseFailure(raw=raw, reason=str(error)))
        else:
            articles.setdefault(article.source_item_id, article)
    return RssParseResult(articles=list(articles.values()), failures=failures)


def _to_article(item: ET.Element, raw: str) -> RssArticle:
    guid_element = item.find("guid")
    guid = (guid_element.text or "").strip() if guid_element is not None else ""
    url = _web_url(item.findtext("link", "").strip())
    if (
        url is None
        and guid_element is not None
        and guid_element.get("isPermaLink", "true") == "true"
    ):
        url = _web_url(guid)
    if url is None:
        raise ValueError("RSS item has no valid article URL")

    title = html_to_text(item.findtext("title", "")) or None
    summary = html_to_text(item.findtext("description", "")) or None
    if title is None and summary is None:
        raise ValueError("RSS item has no title or description")

    return RssArticle(
        source_item_id=guid or url,
        url=url,
        title=title,
        summary=summary,
        published_at=_published_at(item.findtext("pubDate", "")),
        raw=raw,
    )


def _web_url(value: str) -> str | None:
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if (
        parts.scheme in ("https", "http")
        and parts.hostname
        and not any(character.isspace() for character in value)
    ):
        return value
    return None


def _published_at(value: str) -> datetime | None:
    try:
        published = parsedate_to_datetime(value)
        return published.astimezone(UTC) if published.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None
