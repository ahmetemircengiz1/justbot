# covers: ING-020, SEC-071
"""PDF parser: text, pages, tables, running headers, hyphenation, refusals."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.blocks import check_document
from app.child import run
from app.errors import ParseError
from app.parsers import PARSERS
from app.parsers.pdf import MAX_PAGES, WARNING_NO_TEXT, parse_pdf
from tests.pdf_fixtures import INK, Grid, Text, lines, make_pdf

FIXTURES = Path(__file__).parent / "fixtures" / "ytu"
LONG = "Bu satır paragrafın ortasında yer alan ve tipik satır uzunluğunu belirleyen uzun bir satırdır"


def tag(number: int) -> str:
    """Letters, not digits: running-header detection ignores digits, so bodies must differ in words."""
    return "".join(chr(ord("k") + int(digit)) for digit in str(number))


def texts(document: dict) -> list[str]:
    return [item["text"] for item in document["blocks"]]


def joined(document: dict) -> str:
    return "\n".join(texts(document))


def pages_with_footer(count: int, body: callable = lambda n: [f"Bölüm içeriği {tag(n)}. {LONG}"]) -> list[list]:
    pages = []
    for number in range(1, count + 1):
        items = [Text(72, 770, "YTÜ Lisans Eğitim Yönetmeliği")] + lines(body(number), top=740)
        items.append(Text(280, 40, f"Sayfa {number} / {count}"))
        pages.append(items)
    return pages


FIRST = "Öğrenci İşleri Daire Başkanlığı ığdır şişli ve Yıldız Teknik Üniversitesi"
SECOND = "İkinci sayfa çğıöşü ÇĞİÖŞÜ âîû ÂÎÛ ile devam eden Türkçe karakterli metin"


def test_turkish_text_is_read_with_page_numbers() -> None:
    document = parse_pdf(make_pdf([lines([FIRST]), lines([SECOND])]))
    assert [(item["page"], item["text"]) for item in document["blocks"]] == [
        (1, FIRST),
        (2, SECOND),
    ]
    assert document["meta"] == {
        "pages": 2, "ocr_pages": 0, "ocr_low_confidence_pages": 0, "tables": 0, "articles": 0, "warnings": []
    }
    check_document(document)


def test_lines_of_a_paragraph_are_joined_and_a_short_line_ends_it() -> None:
    document = parse_pdf(make_pdf([lines([LONG, LONG, "son satır.", LONG, "bitti."])]))
    assert texts(document) == [f"{LONG} {LONG} son satır.", f"{LONG} bitti."]


def test_hyphenated_word_at_line_end_is_joined() -> None:
    document = parse_pdf(make_pdf([lines([f"{LONG} öğrenci ka-", f"yıt işlemleri {LONG}", "son."])]))
    assert "öğrenci kayıt işlemleri" in joined(document)
    assert "ka-" not in joined(document)


def test_hyphen_before_a_capital_letter_stays() -> None:
    document = parse_pdf(make_pdf([lines([f"{LONG} Ar-", f"Ge merkezi {LONG}", "son."])]))
    assert "Ar-Ge merkezi" in joined(document)


def test_running_header_and_page_number_footer_are_removed() -> None:
    document = parse_pdf(make_pdf(pages_with_footer(5)))
    assert "Yönetmeliği" not in joined(document)
    assert "Sayfa" not in joined(document)
    assert "Bölüm içeriği l." in joined(document)
    assert [item["page"] for item in document["blocks"]] == [1, 2, 3, 4, 5]


def test_line_on_fewer_than_sixty_percent_of_pages_stays() -> None:
    pages = pages_with_footer(5)
    for number in (2, 3, 4):  # header on pages 1 and 5 only: 40%
        pages[number] = pages[number][1:]
    assert joined(parse_pdf(make_pdf(pages))).count("YTÜ Lisans Eğitim Yönetmeliği") == 2


def test_two_page_document_keeps_repeated_lines() -> None:
    assert joined(parse_pdf(make_pdf(pages_with_footer(2)))).count("YTÜ Lisans") == 2


def test_article_lines_differing_only_in_number_are_not_running_headers() -> None:
    document = parse_pdf(make_pdf(pages_with_footer(4, body=lambda n: [f"MADDE {n}", f"Madde metni {n}. {LONG}"])))
    for number in range(1, 5):
        assert f"MADDE {number}" in texts(document)


def test_headings_lists_and_articles_become_their_own_blocks() -> None:
    document = parse_pdf(
        make_pdf([lines(["BİRİNCİ BÖLÜM", f"MADDE 1 – (1) {LONG}", "devamı.", "• Birinci madde", "• İkinci madde", f"a) {LONG}", "b) kısa"])])
    )
    kinds = [(item["type"], item["text"]) for item in document["blocks"]]
    assert kinds == [
        ("heading", "BİRİNCİ BÖLÜM"),
        ("paragraph", f"MADDE 1 – (1) {LONG} devamı."),
        ("list", "• Birinci madde"),
        ("list", "• İkinci madde"),
        ("paragraph", f"a) {LONG}"),
        ("paragraph", "b) kısa"),
    ]
    assert document["blocks"][0]["level"] == 1


TABLE = [["Ders", "Kredi"], ["Matematik", "4"], ["Fizik | Lab", "3"]]
MARKDOWN = "| Ders | Kredi |\n| --- | --- |\n| Matematik | 4 |\n| Fizik \\| Lab | 3 |"


def table_page() -> list:
    return [Text(72, 700, "Tablodan önceki paragraf."), Grid(72, 650, [150, 80], 20, TABLE), Text(72, 560, "Tablodan sonraki paragraf.")]


def test_table_becomes_markdown_in_reading_order_without_duplicate_text() -> None:
    document = parse_pdf(make_pdf([table_page()]))
    assert [(item["type"], item["text"]) for item in document["blocks"]] == [
        ("paragraph", "Tablodan önceki paragraf."),
        ("table", MARKDOWN),
        ("paragraph", "Tablodan sonraki paragraf."),
    ]
    assert document["blocks"][1]["attrs"] == {"rows": 3, "cols": 2}
    assert document["meta"]["tables"] == 1


def test_table_is_found_when_the_page_box_does_not_start_at_zero() -> None:
    shifted = [
        Text(72, 800, "Tablodan önceki paragraf."),
        Grid(72, 750, [150, 80], 20, TABLE),
        Text(72, 660, "Tablodan sonraki paragraf."),
    ]
    document = parse_pdf(make_pdf([shifted], mediabox=(0, 100, 612, 892)))
    assert MARKDOWN in texts(document)
    assert "Matematik" not in joined(document).replace(MARKDOWN, "")


def test_rotated_page_loses_no_text() -> None:
    document = parse_pdf(make_pdf([table_page()], rotate=90))
    text = joined(document)
    for word in ("önceki", "sonraki", "Matematik", "Kredi", "Fizik"):
        assert word in text


def test_framed_single_column_box_stays_running_text() -> None:
    box = Grid(72, 650, [400], 20, [["Çerçeveli paragraf metni"]])
    document = parse_pdf(make_pdf([[box, *lines(["Altındaki satır."], top=600)]]))
    assert {item["type"] for item in document["blocks"]} == {"paragraph"}
    assert "Çerçeveli paragraf metni" in joined(document)
    assert document["meta"]["tables"] == 0


def test_password_protected_pdf_is_refused() -> None:
    with pytest.raises(ParseError) as caught:
        parse_pdf(make_pdf([lines(["Gizli"])], user_password="secret", owner_password="owner"))
    assert caught.value.code == "encrypted_pdf"


def test_pdf_with_owner_restrictions_only_is_read() -> None:
    document = parse_pdf(make_pdf([lines(["Kısıtlı ama açık belge"])], owner_password="owner"))
    assert texts(document) == ["Kısıtlı ama açık belge"]


def test_javascript_and_attachments_are_ignored() -> None:
    data = make_pdf([lines(["Görünen metin"])], javascript="app.alert('x')", attachment=b"ATTACHED SECRET TEXT")
    document = parse_pdf(data)
    assert texts(document) == ["Görünen metin"]
    assert "SECRET" not in json.dumps(document)


@pytest.mark.parametrize("data", [b"%PDF-1.7\n garbage", b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF", b"", b"not a pdf"])
def test_bytes_pdfium_cannot_open_are_corrupt(data: bytes) -> None:
    with pytest.raises(ParseError) as caught:
        parse_pdf(data)
    assert caught.value.code == "corrupt_document"


def test_truncated_pdf_is_corrupt_or_parsed() -> None:
    data = make_pdf([lines(["Yarım kalan belge"])])
    for cut in (len(data) // 3, len(data) // 2, len(data) - 40):
        try:
            check_document(parse_pdf(data[:cut]))
        except ParseError as error:
            assert error.code in {"corrupt_document", "empty_document"}


def test_more_than_the_page_limit_is_refused() -> None:
    with pytest.raises(ParseError) as caught:
        parse_pdf(make_pdf([[]] * (MAX_PAGES + 1)))
    assert caught.value.code == "too_many_pages"


def test_page_limit_itself_is_allowed() -> None:
    document = parse_pdf(make_pdf([lines([f"Sayfa metni {tag(n)} {LONG}"]) for n in range(MAX_PAGES)]))
    assert document["meta"]["pages"] == MAX_PAGES


def test_pages_ocr_cannot_read_are_reported_and_an_unreadable_pdf_fails_as_ocr() -> None:
    document = parse_pdf(make_pdf([lines([LONG]), INK, lines([LONG + " iki"])]))
    assert document["meta"]["warnings"] == [WARNING_NO_TEXT]  # one page in three: not "poorly structured"
    assert document["meta"]["ocr_pages"] == 0  # OCR ran on the drawn page but read nothing
    document = parse_pdf(make_pdf([lines([LONG]), INK, INK]))
    assert document["meta"]["warnings"] == [WARNING_NO_TEXT, "poorly_structured"]
    with pytest.raises(ParseError) as caught:
        parse_pdf(make_pdf([INK, INK]))
    assert caught.value.code == "ocr_failed"


def test_blank_pages_are_neither_ocred_nor_reported(monkeypatch) -> None:
    from app import ocr

    def engine(path: str, dpi: int, timeout: float | None = None) -> ocr.OcrPage:
        raise AssertionError("a blank page went to OCR")

    monkeypatch.setattr(ocr, "ocr_image", engine)
    document = parse_pdf(make_pdf([lines([LONG]), [], lines([LONG + " iki"])]))
    assert document["meta"]["warnings"] == []
    with pytest.raises(ParseError) as caught:
        parse_pdf(make_pdf([[], []]))
    assert caught.value.code == "empty_document"


def test_child_answers_a_pdf_job() -> None:
    result = run("pdf", make_pdf([lines(["Çocuk süreç"])]), PARSERS)
    assert result["ok"] is True
    assert result["blocks"][0]["text"] == "Çocuk süreç"
    assert run("pdf", b"%PDF-1.7 broken", PARSERS) == {"ok": False, "code": "corrupt_document"}


# Golden output for open YTU documents (Spec 02 §3 acceptance).
@pytest.mark.parametrize("name", sorted(path.stem for path in FIXTURES.glob("*.pdf")))
def test_open_ytu_documents_match_their_snapshot(name: str) -> None:
    document = parse_pdf((FIXTURES / f"{name}.pdf").read_bytes())
    check_document(document)
    snapshot = FIXTURES / f"{name}.snapshot.json"
    rendered = json.dumps(document, ensure_ascii=False, indent=1) + "\n"
    if os.environ.get("PARSER_UPDATE_SNAPSHOTS") == "1":
        snapshot.write_text(rendered, encoding="utf-8", newline="\n")
    assert rendered == snapshot.read_text(encoding="utf-8")


def test_ytu_regulation_keeps_its_articles_and_drops_its_running_header() -> None:
    document = parse_pdf((FIXTURES / "gecis-cift-anadal-yan-dal-yonergesi-2026.pdf").read_bytes())
    text = joined(document)
    assert "Doküman No" not in text
    articles = [item["text"].split(" ")[1] for item in document["blocks"] if item["text"].startswith("MADDE ")]
    numbers = [int(value) for value in articles if value.isdigit()]
    assert numbers[:5] == [1, 2, 3, 4, 5]
    assert document["meta"]["pages"] == 31
    assert all(1 <= item["page"] <= 31 for item in document["blocks"])
    assert "| 1. | 21.06.2022 | 2022/04 | 42 |" in text


def test_grade_table_rows_survive_as_markdown() -> None:
    document = parse_pdf((FIXTURES / "dortluk-not-donusum-tablosu.pdf").read_bytes())
    tables = [item["text"] for item in document["blocks"] if item["type"] == "table"]
    assert any("| 3.54 | 89.26 |" in table for table in tables)
    assert document["meta"]["tables"] == len(tables)


@pytest.mark.parametrize(
    ("lines_in", "paragraph"),
    [
        (["öğrenci ka-", "yıt işlemleri"], "öğrenci kayıt işlemleri"),  # a plain hyphen PDFium did not mark
        (["Ar-", "Ge merkezi"], "Ar-Ge merkezi"),
        (["2020-", "2021 yılı"], "2020-2021 yılı"),
        (["bir liste -", "devam"], "bir liste - devam"),
        (["tek satır"], "tek satır"),
    ],
)
def test_plain_hyphen_at_line_end_joins_only_a_split_word(lines_in: list[str], paragraph: str) -> None:
    from app.parsers.pdf import _join_lines

    assert _join_lines(lines_in) == paragraph


def test_content_lines_that_differ_only_in_numbers_are_kept() -> None:
    # Review finding: masking every digit made "Kontenjan: 5" / "Kontenjan: 15" a running footer.
    document = parse_pdf(make_pdf(pages_with_footer(5, body=lambda n: [f"Program {tag(n)} bilgileri", f"Kontenjan: {n * 5}"])))
    for number in range(1, 6):
        assert f"Kontenjan: {number * 5}" in joined(document)
    assert "Sayfa" not in joined(document)


@pytest.mark.parametrize(
    "footer", ["Sayfa {n} / 5", "Page {n} of 5", "- {n} -", "{n}", "Doküman No: YÖ-098; Rev. 05 Sayfa: {n}/5"]
)
def test_page_counter_footers_are_removed(footer: str) -> None:
    pages = [[*lines([f"Gövde {tag(n)} {LONG}"]), Text(280, 40, footer.format(n=n))] for n in range(1, 6)]
    text = joined(parse_pdf(make_pdf(pages)))
    assert footer.format(n=3) not in text
    assert "Gövde n " in text


def test_text_over_the_document_cap_is_too_large(monkeypatch) -> None:
    # Review finding: the 50M-character cap surfaced as `internal` from the schema check.
    import app.parsers.pdf as pdf_module

    monkeypatch.setattr(pdf_module, "MAX_TOTAL_CHARS", 150)
    with pytest.raises(ParseError) as caught:
        parse_pdf(make_pdf([lines([LONG]), lines([LONG])]))
    assert caught.value.code == "too_large"


def test_tables_found_before_pdfplumber_runs_out_of_pages_are_kept(monkeypatch) -> None:
    # Review finding: a page-count mismatch threw away every table already found.
    import app.parsers.pdf as pdf_module

    data = make_pdf([table_page(), table_page()])
    warnings: set[str] = set()
    found = pdf_module._find_tables(data, [0, 1, 2], warnings)
    assert set(found) == {0, 1}
    assert warnings == {pdf_module.WARNING_TABLES_FAILED}


def test_pdfplumber_pages_are_closed_after_use(monkeypatch) -> None:
    # Review finding: unclosed pages kept every parsed layout alive across 300 pages. Each page
    # must be closed before the next one is read, not only when the whole file is closed.
    import pdfplumber.page

    import app.parsers.pdf as pdf_module

    events: list[tuple[str, int]] = []
    original_close, original_find = pdfplumber.page.Page.close, pdfplumber.page.Page.find_tables

    def close(page) -> None:
        events.append(("close", page.page_number))
        original_close(page)

    def find_tables(page, *args, **kwargs):
        events.append(("find", page.page_number))
        return original_find(page, *args, **kwargs)

    monkeypatch.setattr(pdfplumber.page.Page, "close", close)
    monkeypatch.setattr(pdfplumber.page.Page, "find_tables", find_tables)
    pdf_module._find_tables(make_pdf([table_page(), table_page()]), [0, 1], set())
    assert events[:4] == [("find", 1), ("close", 1), ("find", 2), ("close", 2)]
