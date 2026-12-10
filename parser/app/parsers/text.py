"""Plain UTF-8 text: paragraphs separated by blank lines.

The structure-aware TXT/Markdown parser (headings, lists) replaces this for
`txt`, `md` and `note` in #41; normalization (NFC, invisible characters) is #38.
"""

from __future__ import annotations

import re
from typing import Any

from app.blocks import MAX_TEXT_CHARS, block
from app.errors import ParseError

_BLANK_LINES = re.compile(r"\n[ \t]*\n+")


def parse_plain_text(data: bytes) -> dict[str, Any]:
    try:
        text = data.decode("utf-8").removeprefix("\ufeff")
    except UnicodeDecodeError:
        raise ParseError("unsupported_type") from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = []
    for paragraph in _BLANK_LINES.split(text):
        paragraph = paragraph.strip()
        for start in range(0, len(paragraph), MAX_TEXT_CHARS):
            blocks.append(block("paragraph", paragraph[start : start + MAX_TEXT_CHARS]))
    if not blocks:
        raise ParseError("empty_document")
    return {"blocks": blocks, "meta": {"pages": None}}
