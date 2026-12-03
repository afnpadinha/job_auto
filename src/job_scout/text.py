"""Text helpers shared by the sources and the pipeline."""

import re
from html.parser import HTMLParser

# Tags that start a new paragraph (blank line) or a new line.
_PARAGRAPH_TAGS = {
    "p", "div", "section", "article", "ul", "ol", "table", "blockquote",
    "h1", "h2", "h3", "h4", "h5", "h6",
}  # fmt: skip
_LINE_TAGS = {"br", "li", "tr"}
_SKIPPED_TAGS = {"script", "style"}
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
# A tag cut off at the end of truncated markup, such as "<p>Hello</" or "<p>Hello <str".
_CUT_OFF_TAG = re.compile(r"</?(?:[a-zA-Z][^<>]*)?$")


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self._skipping += 1
        elif tag in _PARAGRAPH_TAGS:
            self._parts.append("\n\n")
        elif tag in _LINE_TAGS:
            self._parts.append("\n")
            if tag == "li":
                self._parts.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self._skipping = max(0, self._skipping - 1)
        elif tag in _PARAGRAPH_TAGS:
            self._parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def html_to_text(markup: str) -> str:
    """Turn HTML into plain text, keeping paragraphs and list items on their own lines.

    Entities are decoded, scripts and styles are dropped, and spaces are collapsed.
    Some sources send HTML that is escaped twice, so a second pass runs if tags
    remain after the first.
    """
    text = _extract(markup)
    if _TAG.search(text):
        text = _extract(text)
    return text


def _extract(markup: str) -> str:
    parser = _TextExtractor()
    parser.feed(_CUT_OFF_TAG.sub("", markup))
    parser.close()
    lines = (re.sub(r"[ \t\r\f\v\xa0]+", " ", line).strip() for line in parser.text().split("\n"))
    # at most one blank line in a row, and no blank lines at the start or end
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
