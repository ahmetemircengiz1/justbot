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


def test_markdown_with_too_many_paragraphs_is_packed_not_rejected(monkeypatch) -> None:
    monkeypatch.setattr(structure, "MAX_BLOCKS", 20)
    monkeypatch.setattr(text, "MAX_BLOCKS", 20)
    monkeypatch.setattr(text, "MAX_TEXT_CHARS", 30)
    document = text.parse_markdown("\n\n".join(f"kelime {n:02d}" for n in range(30)).encode())
    assert len(document["blocks"]) == 15 and document["blocks"][0]["text"] == "kelime 00\n\nkelime 01"
    assert {item["type"] for item in document["blocks"]} == {"paragraph"}
    assert "poorly_structured" not in document["meta"]["warnings"]
    few = text.parse_markdown(("# Başlık\n\n" + "\n\n".join(f"kelime {n}" for n in range(10))).encode())
    assert few["blocks"][0]["type"] == "heading"  # under the cap: structure kept


def test_columns_past_the_cap_are_joined_into_the_last_one_not_lost() -> None:
    row = ["başlık", *([""] * 63), "önemli değer", "", "son"]
    found = markdown_table([row, ["a", "b"]])
    assert found is not None and found[2] == 4 and "önemli değer" in found[0]  # padding dropped, nothing cut
    wide = markdown_table([[f"h{n}" for n in range(70)], [f"v{n}" for n in range(70)]])
    assert wide is not None and wide[2] == structure.MAX_TABLE_COLUMNS
    assert "| h62 | h63 h64 h65 h66 h67 h68 h69 |" in wide[0] and "v69 |" in wide[0]


def test_span_padding_stops_at_the_row_cap_but_keeps_the_text() -> None:
    row: list[str] = []
    for n in range(10):
        row.append(f"h{n}")
        structure.pad_span(row, 64)
    assert len(row) == structure.MAX_ROW_PADDING + 6  # 4 full spans, then the text only
    assert [cell for cell in row if cell] == [f"h{n}" for n in range(10)]
    small: list[str] = ["a"]
    structure.pad_span(small, 3)
    assert small == ["a", "", ""]


def test_a_very_wide_row_beside_many_rows_builds_no_matrix() -> None:
    rows = [["x"] * 200_000] + [["y"] for _ in range(200_000)]
    found = markdown_table(rows)
    assert found is not None and found[1] == 200_001 and found[2] == structure.MAX_TABLE_COLUMNS
    assert found[0].count("x") == 200_000
