"""The parse result the worker accepts from the sandbox (Spec 02 §3; ARC-010).

The worker does not trust the sandbox: a parser that a hostile document took
over controls what it sends back. Every result is checked here again before
anything downstream (chunking, embedding) sees it. These are the same rules
as `parser/app/blocks.py`; `tests/test_property_parser_contract.py` keeps the two in
step.

A document is `{"blocks": [...], "meta": {...}}`; a block is
`{"type", "level", "text", "page", "attrs"}` with `type` one of heading,
paragraph, list, table, article.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# A lone surrogate is a valid Python str but not encodable UTF-8: it must never reach the wire.
SURROGATE = re.compile("[\ud800-\udfff]")
BLOCK_TYPES = ("heading", "paragraph", "list", "table", "article")
BLOCK_KEYS = frozenset({"type", "level", "text", "page", "attrs"})
META_KEYS = frozenset({"pages", "ocr_pages", "ocr_low_confidence_pages", "tables", "articles", "warnings"})
META_COUNTS = ("pages", "ocr_pages", "ocr_low_confidence_pages", "tables", "articles")
# Quality warnings (ING-025); each has a TR/EN text in app.i18n.messages.QUALITY_WARNINGS.
WARNINGS = (
    "pages_without_text", "table_detection_failed", "ocr_low_confidence", "ocr_incomplete", "poorly_structured"
)
MAX_BLOCKS = 100_000
MAX_TEXT_CHARS = 200_000
MAX_TOTAL_CHARS = 50_000_000
MAX_LEVEL = 9
MAX_PAGE = 100_000
MAX_ATTRS = 16
MAX_ATTR_KEY = 32
MAX_ATTR_TEXT = 200
MAX_WARNINGS = 32


@dataclass(frozen=True)
class ParsedDocument:
    blocks: list[dict[str, Any]]
    meta: dict[str, Any]


def _small_int(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _name_ok(value: Any) -> bool:
    return isinstance(value, str) and value.isascii() and value.replace("_", "").isalnum() and 0 < len(value) <= MAX_ATTR_KEY


def _attr_ok(key: Any, value: Any) -> bool:
    if not _name_ok(key):
        return False
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, int):
        return -(2**53) <= value <= 2**53
    if isinstance(value, float):
        return value == value and abs(value) != float("inf")
    return isinstance(value, str) and len(value) <= MAX_ATTR_TEXT and not SURROGATE.search(value)


def check_block(item: Any) -> int:
    """Raise ValueError unless `item` is a valid block; returns its text length."""
    if not isinstance(item, dict) or set(item) != BLOCK_KEYS:
        raise ValueError("block keys")
    if item["type"] not in BLOCK_TYPES:
        raise ValueError("block type")
    text = item["text"]
    if not isinstance(text, str) or len(text) > MAX_TEXT_CHARS or SURROGATE.search(text):
        raise ValueError("block text")
    if item["level"] is not None and not _small_int(item["level"], 0, MAX_LEVEL):
        raise ValueError("block level")
    if item["page"] is not None and not _small_int(item["page"], 1, MAX_PAGE):
        raise ValueError("block page")
    attrs = item["attrs"]
    if not isinstance(attrs, dict) or len(attrs) > MAX_ATTRS or not all(_attr_ok(k, v) for k, v in attrs.items()):
        raise ValueError("block attrs")
    return len(text)


def check_meta(meta: Any) -> None:
    if not isinstance(meta, dict) or not set(meta) <= META_KEYS:
        raise ValueError("meta keys")
    for key in META_COUNTS:
        if key in meta and meta[key] is not None and not _small_int(meta[key], 0, MAX_BLOCKS):
            raise ValueError("meta count")
    warnings = meta.get("warnings", [])
    if not isinstance(warnings, list) or len(warnings) > MAX_WARNINGS:
        raise ValueError("meta warnings")
    if not all(isinstance(warning, str) and warning in WARNINGS for warning in warnings) or len(set(warnings)) != len(warnings):
        raise ValueError("meta warning")


def check_document(document: Any) -> ParsedDocument:
    """The checked document; ValueError unless it follows the rules above."""
    if not isinstance(document, dict) or set(document) != {"blocks", "meta"}:
        raise ValueError("document keys")
    blocks = document["blocks"]
    if not isinstance(blocks, list) or len(blocks) > MAX_BLOCKS:
        raise ValueError("blocks")
    total = 0
    for item in blocks:
        total += check_block(item)
        if total > MAX_TOTAL_CHARS:
            raise ValueError("document text")
    check_meta(document["meta"])
    return ParsedDocument(blocks, document["meta"])
