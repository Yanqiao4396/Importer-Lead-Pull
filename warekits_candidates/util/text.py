"""HTML -> plain text shaped like a browser's innerText: table cells joined by tabs, rows by newlines.

The plain_http path uses this so the parser sees the same text whether a page came from
httpx or from Playwright's page.inner_text("body").
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

_BLOCK = {"address", "article", "aside", "blockquote", "div", "dl", "dt", "dd", "fieldset", "figcaption",
          "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main",
          "nav", "ol", "p", "pre", "section", "table", "thead", "tbody", "tfoot", "ul", "caption"}
_SKIP = {"script", "style", "noscript", "template", "svg", "head", "iframe", "canvas"}


class _Walker(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.row: list[str] | None = None
        self.cell: list[str] | None = None

    def _nl(self) -> None:
        if self.out and not self.out[-1].endswith("\n"):
            self.out.append("\n")

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag == "tr":
            self._nl()
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
        elif tag == "br":
            if self.cell is not None:
                self.cell.append(" ")
            else:
                self.out.append("\n")
        elif tag in _BLOCK and self.cell is None:
            self._nl()

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in ("td", "th") and self.row is not None and self.cell is not None:
            self.row.append(re.sub(r"\s+", " ", "".join(self.cell)).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self._nl()
            self.out.append("\t".join(self.row) + "\n")
            self.row = None
        elif tag in _BLOCK and self.cell is None:
            self._nl()

    def handle_data(self, data):
        if self.skip:
            return
        if self.cell is not None:
            self.cell.append(data)
        elif self.row is not None:
            return  # whitespace between cells
        else:
            self.out.append(re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    w = _Walker()
    w.feed(html or "")
    w.close()
    lines = []
    for line in "".join(w.out).split("\n"):
        line = line.strip("  \r") if "\t" not in line else line.replace(" ", " ").strip(" \r")
        if line:
            lines.append(line)
    return "\n".join(lines)


def visible_text(html: str, limit: int = 4000) -> str:
    """Compact visible text for AI evidence (website pages)."""
    t = re.sub(r"[ \t]+", " ", html_to_text(html))
    return t[:limit]
