# covers: ING-012
from __future__ import annotations

import pytest

from app.blocks import MAX_ATTRS, MAX_BLOCKS, MAX_TEXT_CHARS, block, check_block, check_document


def _doc(*blocks, **meta):
    return {"blocks": list(blocks), "meta": meta}


def test_valid_document_passes():
    check_document(
        _doc(
            block("heading", "Yönetmelik", level=1, page=1),
            block("paragraph", "Madde 1", page=1, attrs={"article": "1", "ocr": False, "score": 0.5}),
            block("table", "a | b", attrs={"rows": 2}),
            pages=3,
            ocr_pages=0,
            tables=1,
            ocr_low_confidence_pages=0,
            articles=1,
            warnings=["ocr_low_confidence", "poorly_structured"],
        )
    )


@pytest.mark.parametrize(
    "item",
    [
        None,
        [],
        {"type": "paragraph", "level": None, "text": "x", "page": None},
        {**block("paragraph", "x"), "extra": 1},
        block("image", "x"),
        {**block("paragraph", "x"), "text": 5},
        block("paragraph", "x" * (MAX_TEXT_CHARS + 1)),
        block("heading", "x", level=10),
        block("heading", "x", level=-1),
        {**block("heading", "x"), "level": True},
        block("paragraph", "x", page=0),
        {**block("paragraph", "x"), "page": "1"},
        {**block("paragraph", "x"), "attrs": []},
        block("paragraph", "x", attrs={"bad key": 1}),
        block("paragraph", "x", attrs={"": 1}),
        block("paragraph", "x", attrs={"k": [1]}),
        block("paragraph", "x", attrs={"k": {"a": 1}}),
        block("paragraph", "x", attrs={"k": "x" * 201}),
        block("paragraph", "x", attrs={"k": float("nan")}),
        block("paragraph", "x", attrs={"k": float("inf")}),
        block("paragraph", "x", attrs={"k": 2**60}),
        block("paragraph", "x", attrs={f"k{i}": i for i in range(MAX_ATTRS + 1)}),
    ],
)
def test_invalid_blocks_are_refused(item):
    with pytest.raises(ValueError):
        check_block(item)


@pytest.mark.parametrize(
    "document",
    [
        None,
        {"blocks": []},
        {"blocks": [], "meta": {}, "extra": 1},
        {"blocks": {}, "meta": {}},
        {"blocks": [block("paragraph", "x")] * (MAX_BLOCKS + 1), "meta": {}},
        _doc(unknown=1),
        _doc(pages=-1),
        _doc(pages=True),
        _doc(warnings="low_text"),
        _doc(warnings=["not ok!"]),
        _doc(warnings=["w"] * 33),
        _doc(warnings=["low_text"]),  # not a known quality warning
        _doc(warnings=["poorly_structured", "poorly_structured"]),
        _doc(articles=-1),
        _doc(ocr_low_confidence_pages=1.5),
        {"blocks": [], "meta": []},
    ],
)
def test_invalid_documents_are_refused(document):
    with pytest.raises(ValueError):
        check_document(document)


def test_total_text_is_capped(monkeypatch):
    import app.blocks as blocks

    monkeypatch.setattr(blocks, "MAX_TOTAL_CHARS", 10)
    check_document(_doc(block("paragraph", "x" * 5), block("paragraph", "y" * 5)))
    with pytest.raises(ValueError):
        check_document(_doc(block("paragraph", "x" * 5), block("paragraph", "y" * 6)))


def test_attr_boundaries():
    check_block(block("paragraph", "x", attrs={"k": "x" * 200, "n": 2**53, "m": -(2**53), "z": None}))
    check_block(block("paragraph", "x", attrs={f"k{i}": i for i in range(MAX_ATTRS)}))
    check_block(block("heading", "x", level=9, page=100_000))
    with pytest.raises(ValueError):
        check_block(block("paragraph", "x", page=100_001))


@pytest.mark.parametrize("value", [chr(0xD800), "ok" + chr(0xDFFF), chr(0xDBFF) + chr(0xDC00)])
def test_lone_surrogates_are_refused(value):
    with pytest.raises(ValueError):
        check_block(block("paragraph", value))
    with pytest.raises(ValueError):
        check_block(block("paragraph", "x", attrs={"k": value}))


def test_astral_characters_are_fine():
    check_block(block("paragraph", chr(0x1F600), attrs={"k": chr(0x10FFFF)}))
