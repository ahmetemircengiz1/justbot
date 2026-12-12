"""The quality report stored on a document version (ING-025, `document_versions.quality`).

Built from the checked parse result's `meta`. The panel shows the counts, one
TR/EN line per warning (`app.i18n.messages.QUALITY_WARNINGS`), and, when
`suggest_restructure` is set, the advice to upload a better structured
document. Storing it happens in the ingestion pipeline (#45).
"""

from __future__ import annotations

from typing import Any

from app.services.content.parsed import META_COUNTS, ParsedDocument

POORLY_STRUCTURED = "poorly_structured"


def quality_report(document: ParsedDocument) -> dict[str, Any]:
    meta = document.meta
    report: dict[str, Any] = {key: meta.get(key) for key in META_COUNTS}
    pages, ocr_pages = report["pages"], report["ocr_pages"]
    report["ocr_ratio"] = round(ocr_pages / pages, 3) if pages and ocr_pages is not None else None
    report["warnings"] = list(meta.get("warnings", []))
    report["suggest_restructure"] = POORLY_STRUCTURED in report["warnings"]
    return report
