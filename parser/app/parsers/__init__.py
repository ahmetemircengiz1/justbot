"""Parsers by document kind. Each takes the raw bytes and returns a document (app.blocks).

A parser raises `ParseError(code)` for a user-facing failure (an encrypted PDF,
an empty document). Panel notes are Markdown.

A child parses one document and exits, so a parser module is imported only when
its kind is asked for: a PDF job does not pay for loading trafilatura and lxml.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

from app.errors import ParseError

__all__ = ["PARSERS", "ParseError", "Parser"]

Parser = Callable[[bytes], dict[str, Any]]


def _lazy(module: str, name: str) -> Parser:
    def parse(data: bytes) -> dict[str, Any]:
        return getattr(importlib.import_module(module), name)(data)

    parse.__name__ = name
    return parse


PARSERS: dict[str, Parser] = {
    "pdf": _lazy("app.parsers.pdf", "parse_pdf"),
    "docx": _lazy("app.parsers.docx", "parse_docx"),
    "html": _lazy("app.parsers.html", "parse_html"),
    "page": _lazy("app.parsers.webpage", "parse_page"),
    "txt": _lazy("app.parsers.text", "parse_plain_text"),
    "md": _lazy("app.parsers.text", "parse_markdown"),
    "note": _lazy("app.parsers.text", "parse_markdown"),
}
