"""Parsers by document kind. Each takes the raw bytes and returns a document (app.blocks).

A parser raises `ParseError(code)` for a user-facing failure (an encrypted PDF,
an empty document). Kinds without a parser yet answer `internal`; the OCR,
DOCX and HTML parsers and the structured text/Markdown parser arrive in
#39-#41. Plain text is parsed here so the sandbox can be exercised end to end.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.errors import ParseError
from app.parsers.pdf import parse_pdf
from app.parsers.text import parse_plain_text

__all__ = ["PARSERS", "ParseError", "Parser"]

Parser = Callable[[bytes], dict[str, Any]]


PARSERS: dict[str, Parser] = {
    "pdf": parse_pdf,
    "txt": parse_plain_text,
    "md": parse_plain_text,
    "note": parse_plain_text,
}
