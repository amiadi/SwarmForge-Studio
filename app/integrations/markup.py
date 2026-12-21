"""Turning a service's rich text into the plain Markdown the web interface
shows (web/src/lib/richtext.tsx draws it with React elements only, so
nothing a service sends runs as HTML), and plain text back into the
service's format.

Only the common shapes are kept: headings, paragraphs, line breaks,
lists, quotes, code, links (http/https only), bold and italic. Tables
become one line per row with cells split by " | ". Everything else
(macros, scripts, styles, images) is dropped or reduced to its text.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

_BLOCK = {"p", "div", "section", "article", "header", "footer", "table", "tr", "blockquote"}
_SKIP = {"script", "style", "head", "title", "noscript", "template"}
_SPACES = re.compile(r"[ \t\r\f\v]+")
_BLANKS = re.compile(r"\n{3,}")


class _ToMarkdown(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.pre = 0
        self.lists: list[list[int]] = []  # [ordered (0/1), counter]
        self.quote = 0
        self.href: list[str | None] = []
        self.link_text: list[list[str]] = []
        self.cells: list[str] | None = None
        self.cell: list[str] | None = None

    # Text goes to the open link, the open table cell, or the output.
    def _write(self, text: str) -> None:
        if self.link_text:
            self.link_text[-1].append(text)
        elif self.cell is not None:
            self.cell.append(text)
        else:
            self.out.append(text)

    def _newline(self, count: int = 1) -> None:
        if self.cell is not None:
            self.cell.append(" ")
            return
        prefix = "> " * self.quote
        self.out.append(("\n" * count) + prefix)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._newline(2)
            self._write("#" * int(tag[1]) + " ")
        elif tag == "br":
            self._newline()
        elif tag == "blockquote":
            self.quote += 1
            self._newline(2)
        elif tag in _BLOCK:
            if tag == "tr":
                self.cells = []
            self._newline(2 if tag != "tr" else 1)
        elif tag in {"td", "th"}:
            self.cell = []
        elif tag in {"ul", "ol"}:
            self.lists.append([1 if tag == "ol" else 0, 0])
            self._newline()
        elif tag == "li":
            depth = max(len(self.lists) - 1, 0)
            marker = "- "
            if self.lists and self.lists[-1][0]:
                self.lists[-1][1] += 1
                marker = f"{self.lists[-1][1]}. "
            self._newline()
            self._write("  " * depth + marker)
        elif tag == "pre":
            self.pre += 1
            self._newline(2)
            self._write("```\n")
        elif tag == "code" and not self.pre:
            self._write("`")
        elif tag in {"strong", "b"}:
            self._write("**")
        elif tag in {"em", "i"}:
            self._write("*")
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            self.href.append(href if href.startswith(("http://", "https://")) else None)
            self.link_text.append([])
        elif tag == "hr":
            self._newline(2)
            self._write("---")
            self._newline(2)

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP:
            self.skip = max(self.skip - 1, 0)
            return
        if self.skip:
            return
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._newline(2)
        elif tag == "blockquote":
            self.quote = max(self.quote - 1, 0)
            self._newline(2)
        elif tag in {"td", "th"} and self.cell is not None:
            text = _SPACES.sub(" ", "".join(self.cell)).strip()
            self.cell = None
            if self.cells is not None:
                self.cells.append(text)
        elif tag == "tr" and self.cells is not None:
            row = " | ".join(c for c in self.cells if c)
            self.cells = None
            if row:
                self._write(row)
            self._newline()
        elif tag in _BLOCK:
            self._newline(2)
        elif tag in {"ul", "ol"}:
            if self.lists:
                self.lists.pop()
            self._newline()
        elif tag == "pre":
            self.pre = max(self.pre - 1, 0)
            self._write("\n```")
            self._newline(2)
        elif tag == "code" and not self.pre:
            self._write("`")
        elif tag in {"strong", "b"}:
            self._write("**")
        elif tag in {"em", "i"}:
            self._write("*")
        elif tag == "a" and self.link_text:
            text = _SPACES.sub(" ", "".join(self.link_text.pop())).strip()
            href = self.href.pop() if self.href else None
            if href and text:
                self._write(f"[{text.replace(']', ')')}]({href.replace(' ', '%20')})")
            else:
                self._write(text)

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        if self.pre:
            self._write(data)
            return
        text = _SPACES.sub(" ", data.replace("\n", " "))
        if text.strip() or (self.out and not self.out[-1].endswith((" ", "\n"))):
            self._write(text)


def html_to_markdown(source: str | None, limit: int = 60_000) -> str:
    """Readable Markdown from a service's HTML (a Confluence page's view,
    an email's body). Bounded, so one huge page can't fill a reply."""
    if not source:
        return ""
    parser = _ToMarkdown()
    parser.feed(source)
    parser.close()
    lines = [line.rstrip() for line in "".join(parser.out).split("\n")]
    text = _BLANKS.sub("\n\n", "\n".join(lines)).strip()
    if len(text) > limit:
        text = text[:limit] + "\n\n…"
    return text


def text_to_html_paragraphs(text: str) -> str:
    """Plain text as simple HTML paragraphs (blank lines split them, line
    breaks inside one stay). Everything is escaped."""
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    return "".join(
        "<p>" + "<br/>".join(html.escape(line) for line in block.splitlines()) + "</p>"
        for block in blocks
    )
