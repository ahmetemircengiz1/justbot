"""Plain UTF-8 text: paragraphs separated by blank lines.

The structure-aware TXT/Markdown parser (headings, lists) replaces this for
`txt`, `md` and `note` in #41; the worker normalizes the text (NFC, invisible characters, #38).
"""

from __future__ import annotations

import re
from typing import Any

from app import quality
from app.blocks import MAX_BLOCKS, MAX_TEXT_CHARS, block
from app.errors import ParseError

_BLANK_LINES = re.compile(r"\n[ \t]*\n+")


def parse_plain_text(data: bytes | bytearray) -> dict[str, Any]:
    try:
        text = bytes(data).decode("utf-8").removeprefix("\ufeff")
    except UnicodeDecodeError:
        raise ParseError("unsupported_type") from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    pieces: list[str] = []
    for paragraph in _BLANK_LINES.split(text):
        paragraph = paragraph.strip()
        pieces.extend(paragraph[start : start + MAX_TEXT_CHARS] for start in range(0, len(paragraph), MAX_TEXT_CHARS))
    if not pieces:
        raise ParseError("empty_document")
    if len(pieces) > MAX_BLOCKS:
        pieces = _pack(pieces)
    blocks = [block("paragraph", piece) for piece in pieces]
    return {"blocks": blocks, "meta": quality.summarize(blocks, set(), pages=None)}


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
