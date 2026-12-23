"""HTML to the plain text a person would read, with bullets and headings kept on own lines."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

_BLOCKS = {
    "address", "article", "blockquote", "br", "dd", "div", "dl", "dt", "footer", "h1", "h2",
    "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "ol", "p", "section", "table", "tr", "ul",
}  # fmt: skip
_PASTED_IMAGE = re.compile(r"\[?data:image/[^\s\]\"')]+\]?")
_SILENT = {"script", "style", "noscript", "template"}


class _Reader(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._silent = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SILENT:
            self._silent += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in _BLOCKS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SILENT:
            self._silent = max(0, self._silent - 1)
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._silent:
            # A line break in HTML source is only a space on the page.
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(markup: str) -> str:
    reader = _Reader()
    reader.feed(markup)
    reader.close()
    return tidy("".join(reader.parts))


def escaped_html_to_text(markup: str) -> str:
    """Greenhouse sends HTML whose own tags are escaped, so it has to be unescaped once."""
    return html_to_text(html.unescape(markup))


def tidy(text: str) -> str:
    text = _PASTED_IMAGE.sub("", text)
    text = text.replace("\u00a0", " ").replace("\u200b", "").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    kept: list[str] = []
    bullet = False
    for line in lines:
        if line in ("-", "•", "·"):
            bullet = True  # The bullet's own text sits in a paragraph on the next line.
        elif line:
            line = re.sub(r"^[•·▪●]\s*", "- ", line)
            kept.append(f"- {line}" if bullet and not line.startswith("- ") else line)
            bullet = False
    return "\n".join(kept)


def snippet(text: str, limit: int = 240) -> str:
    """Short evidence for a decision: one line, cut at a word."""
    line = re.sub(r"\s+", " ", text).strip()
    return line if len(line) <= limit else line[:limit].rsplit(" ", 1)[0] + "…"
