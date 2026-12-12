"""Document quality report (ING-025), the `meta` part of every parse result.

Counts (pages, OCR pages, low-confidence OCR pages, tables, articles) and
warnings. `poorly_structured` is the suggestion the panel turns into "this
document is not well structured, results may be weak": more than half of the
pages scanned or unreadable, unsure OCR, or a long paged document with neither
headings nor articles. Plain text cannot mark headings reliably, so its parser
asks for no structure judgement (`judge_structure=False`).
"""

from __future__ import annotations

import re
from typing import Any

ARTICLE = re.compile(r"^(madde|article)\s+\d+", re.IGNORECASE)
OCR_SHARE_FOR_WEAK = 0.5
MIN_BLOCKS_FOR_STRUCTURE = 10

NO_TEXT = "pages_without_text"
TABLES_FAILED = "table_detection_failed"
OCR_LOW_CONFIDENCE = "ocr_low_confidence"
OCR_INCOMPLETE = "ocr_incomplete"
POORLY_STRUCTURED = "poorly_structured"


def summarize(
    blocks: list[dict[str, Any]],
    warnings: set[str],
    *,
    pages: int | None,
    ocr_pages: int = 0,
    low_confidence_pages: int = 0,
    unreadable_pages: int = 0,
    tables: int = 0,
    judge_structure: bool = True,
) -> dict[str, Any]:
    articles = sum(1 for item in blocks if item["type"] != "table" and ARTICLE.match(item["text"]))
    headings = sum(1 for item in blocks if item["type"] == "heading")
    found = set(warnings)
    if low_confidence_pages:
        found.add(OCR_LOW_CONFIDENCE)
    if unreadable_pages:
        found.add(NO_TEXT)
    if (
        low_confidence_pages
        or (pages and (ocr_pages + unreadable_pages) / pages > OCR_SHARE_FOR_WEAK)
        or (judge_structure and len(blocks) >= MIN_BLOCKS_FOR_STRUCTURE and not headings and not articles)
    ):
        found.add(POORLY_STRUCTURED)
    return {
        "pages": pages,
        "ocr_pages": ocr_pages,
        "ocr_low_confidence_pages": low_confidence_pages,
        "tables": tables,
        "articles": articles,
        "warnings": sorted(found),
    }
