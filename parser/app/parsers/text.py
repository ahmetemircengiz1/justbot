"""UTF-8 text and Markdown (ING-023 for the HTML inside them).

Markdown (`md`, and panel notes, which are Markdown) is rendered to HTML with
markdown-it (CommonMark with tables and strikethrough, raw HTML allowed), then
cleaned and walked exactly like an HTML page: an HTML block that hides text
(`<div hidden>`, a `display:none` style, ...) hides the Markdown inside it too,
as it would in a browser.

Plain text keeps its words. HTML elements in it, if any, are read the same way
(hidden ones removed, tags dropped); the text is then split into paragraphs at
blank lines, with headings (a short all-caps line on its own), bulleted lists
and article starts (`MADDE n`) recognised. Plain text cannot mark headings
reliably, so it is not judged for structure in the quality report.

A text or Markdown file with more paragraphs than a document may have blocks (a
word list) has neighbouring paragraphs packed into blocks instead of failing.
"""

from __future__ import annotations

import re
from typing import Any

from markdown_it import MarkdownIt

from app.blocks import MAX_BLOCKS, MAX_TEXT_CHARS
from app.errors import ParseError
from app.parsers import markup
from app.parsers.structure import Builder, decode, squeeze
from app.quality import ARTICLE

HEADING_MAX_CHARS = 120
_BLANK_LINES = re.compile(r"\n[ \t]*\n+")
_BULLET = re.compile("^\\s*[" + re.escape("".join(map(chr, (0x2022, 0x25AA, 0x25CF, 0x25E6, 0x2023, 0x2043, 0x00B7, 0x2D, 0x2A, 0x2B)))) + r"]\s+")
_MARKDOWN = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])


def parse_markdown(data: bytes | bytearray) -> dict[str, Any]:
    html = _MARKDOWN.render(decode(data))
    if not html.strip():
        raise ParseError("empty_document")
    root = markup.clean(markup.parse_document(html))
    builder = Builder(limit_blocks=False)
    markup.blocks_from_tree(root, builder)
    if len(builder.blocks) <= MAX_BLOCKS:
        return builder.finish()
    # More blocks than a document may have (a word list): packed like plain text, structure lost.
    packed = Builder()
    for piece in _pack([item["text"] for item in builder.blocks]):
        packed.add("paragraph", piece)
    return packed.finish(judge_structure=False)


def parse_plain_text(data: bytes | bytearray) -> dict[str, Any]:
    text = decode(data).replace("\r\n", "\n").replace("\r", "\n")
    if markup.has_markup(text):
        text = _visible_text(text)
    pieces = list(_pieces(text))
    if not pieces:
        raise ParseError("empty_document")
    builder = Builder()
    if len(pieces) > MAX_BLOCKS:
        for piece in _pack([body for _, body in pieces]):
            builder.add("paragraph", piece)
        return builder.finish(judge_structure=False)
    for kind, body in pieces:
        builder.add(kind, body, level=1 if kind == "heading" else None)
    return builder.finish(judge_structure=False)


def _visible_text(text: str) -> str:
    """The text with hidden HTML elements removed and tags dropped; line breaks kept, block
    elements and <br> on lines of their own."""
    try:
        root = markup.clean(markup.parse_document(text))
    except ParseError:
        return ""
    lines: list[str] = []
    for chunk in _line_texts(root):
        lines.append(chunk)
    return "".join(lines)


def _line_texts(element: Any) -> Any:
    stack: list[tuple[Any, bool]] = [(element, False)]
    while stack:
        node, closing = stack.pop()
        tag = node.tag.lower() if isinstance(node.tag, str) else ""
        if closing:
            if tag in markup.BLOCK_TAGS or tag == "br":
                yield "\n"
            if node is not element and node.tail:
                yield node.tail
            continue
        if tag in markup.BLOCK_TAGS:
            yield "\n"
        if node.text:
            yield node.text
        stack.append((node, True))
        stack.extend((child, False) for child in reversed(list(node)))


def _pieces(text: str) -> Any:
    """(kind, text) in reading order."""
    for paragraph in _BLANK_LINES.split(text):
        lines = [line.strip() for line in paragraph.split("\n") if line.strip()]
        if not lines:
            continue
        if len(lines) == 1 and _is_heading(lines[0]):
            yield "heading", lines[0]
            continue
        current: list[str] = []
        kind = "paragraph"
        for line in lines:
            bullet = _BULLET.match(line) is not None
            starts = bullet or ARTICLE.match(line) is not None
            if starts and current and not (bullet and kind == "list"):
                yield kind, _join(current, kind)
                current = []
            if starts:
                kind = "list" if bullet else "paragraph"
            current.append(line)  # in a list, a line without a bullet continues the item above
        if current:
            yield kind, _join(current, kind)


def _join(lines: list[str], kind: str) -> str:
    if kind != "list":
        return squeeze(" ".join(lines))
    items: list[str] = []
    for line in lines:
        if _BULLET.match(line):
            items.append(line)
        elif items:
            items[-1] += " " + line
        else:
            items.append(line)
    return "\n".join(items)


def _is_heading(line: str) -> bool:
    letters = [char for char in line if char.isalpha()]
    return (
        len(line) <= HEADING_MAX_CHARS
        and len(letters) >= 3
        and not any(char.islower() for char in letters)
        and ARTICLE.match(line) is None
        and not line.endswith((",", ";", ":"))
    )


def _pack(pieces: list[str]) -> list[str]:
    """Join neighbouring paragraphs (blank line between) into blocks of at most MAX_TEXT_CHARS,
    for a text with more paragraphs than a document may have blocks (a word list, a log)."""
    packed: list[str] = []
    current = ""
    for piece in pieces:
        if current and len(current) + 2 + len(piece) <= MAX_TEXT_CHARS:
            current += "\n\n" + piece
        else:
            if current:
                packed.append(current)
            current = piece
    packed.append(current)
    if len(packed) > MAX_BLOCKS:
        raise ParseError("too_large")
    return packed
