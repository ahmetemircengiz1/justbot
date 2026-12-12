# covers: ING-025
"""Quality report built from the sandbox's meta, and its TR/EN warning texts."""

from __future__ import annotations

import pytest

from app.i18n.messages import QUALITY_WARNINGS
from app.services.content.parsed import WARNINGS, check_document
from app.services.content.quality import quality_report


def parsed(**meta):
    return check_document({"blocks": [], "meta": meta})


def test_every_quality_warning_has_turkish_and_english_text() -> None:
    assert set(QUALITY_WARNINGS) == set(WARNINGS)
    for texts in QUALITY_WARNINGS.values():
        assert set(texts) == {"tr", "en"} and all(texts.values())


def test_report_carries_counts_ratio_and_suggestion() -> None:
    report = quality_report(
        parsed(pages=8, ocr_pages=6, ocr_low_confidence_pages=1, tables=2, articles=14,
               warnings=["ocr_low_confidence", "poorly_structured"])
    )
    assert report == {
        "pages": 8, "ocr_pages": 6, "ocr_low_confidence_pages": 1, "tables": 2, "articles": 14,
        "ocr_ratio": 0.75, "warnings": ["ocr_low_confidence", "poorly_structured"], "suggest_restructure": True,
    }


@pytest.mark.parametrize(("meta", "ratio"), [({"pages": None, "ocr_pages": 0}, None), ({"pages": 0}, None), ({}, None), ({"pages": 3, "ocr_pages": 1}, 0.333)])
def test_ocr_ratio_only_with_pages(meta, ratio) -> None:
    report = quality_report(parsed(**meta))
    assert report["ocr_ratio"] == ratio
    assert report["suggest_restructure"] is False
