# covers: ING-022, ING-023, ING-012
"""The block builder shared by the DOCX, HTML, Markdown and text parsers."""

from __future__ import annotations

import pytest

from app.errors import ParseError
from app.parsers import structure, text
from app.parsers.structure import Builder, markdown_table


def test_heading_levels_are_kept_between_1_and_9() -> None:
    builder = Builder()
    for level in (0, 1, 9, 12):
        builder.add("heading", "Başlık", level=level)
    assert [item["level"] for item in builder.blocks] == [1, 1, 9, 9]


def test_blank_text_adds_nothing_and_an_empty_builder_is_an_empty_document() -> None:
    builder = Builder()
    builder.add("paragraph", "  \n ")
    with pytest.raises(ParseError) as caught:
        builder.finish()
    assert caught.value.code == "empty_document"


def test_document_caps_are_too_large(monkeypatch) -> None:
    monkeypatch.setattr(structure, "MAX_TOTAL_CHARS", 10)
    builder = Builder()
    builder.add("paragraph", "12345")
    with pytest.raises(ParseError) as caught:
        builder.add("paragraph", "678901")
    assert caught.value.code == "too_large"
    monkeypatch.setattr(structure, "MAX_BLOCKS", 2)
    monkeypatch.setattr(structure, "MAX_TOTAL_CHARS", 10**6)
    builder = Builder()
    builder.add("paragraph", "a")
    builder.add("paragraph", "b")
    with pytest.raises(ParseError):
        builder.add("paragraph", "c")


def test_markdown_table_drops_empty_rows_and_columns_and_caps_width() -> None:
    assert markdown_table([["a", "", "b"], ["", "", ""], ["c", "", "d"]]) == ("| a | b |\n| --- | --- |\n| c | d |", 2, 2)
    assert markdown_table([["tek"], ["sütun"]]) is None
    assert markdown_table([[""]]) is None
    wide = markdown_table([[str(n) for n in range(100)]])
    assert wide is not None and wide[2] == structure.MAX_TABLE_COLUMNS
    assert markdown_table([["a\\b", "c|d"]])[0].startswith("| a\\\\b | c\\|d |")


def test_plain_text_with_too_many_paragraphs_is_packed_and_not_judged(monkeypatch) -> None:
    monkeypatch.setattr(text, "MAX_BLOCKS", 20)
    monkeypatch.setattr(text, "MAX_TEXT_CHARS", 30)
    document = text.parse_plain_text("\n\n".join(f"paragraf {n:02d}" for n in range(30)).encode())
    assert len(document["blocks"]) == 15 and document["blocks"][0]["text"] == "paragraf 00\n\nparagraf 01"
    assert "poorly_structured" not in document["meta"]["warnings"]  # 15 blocks, no headings: still not judged
