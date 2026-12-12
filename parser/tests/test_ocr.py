# covers: ING-021, ING-025
"""OCR of scanned PDF pages and the quality report."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

from app import ocr, quality
from app.blocks import block, check_document
from app.config import Limits
from app.errors import ParseError
from app.parsers import pdf as pdf_module
from app.parsers.pdf import OCR_MAX_PIXELS, parse_pdf
from tests.pdf_fixtures import INK, Grid, Text, lines, make_pdf, scanned_pdf

LONG = "Bu satır paragrafın ortasında yer alan ve tipik satır uzunluğunu belirleyen uzun bir satırdır"
SCAN = [
    "BİRİNCİ BÖLÜM",
    "MADDE 1 - (1) Öğrencilerin çift anadal başvuru şartları",
    "Şişli, Iğdır, Çağlayan, Gümüşhane, İstanbul",
]
TSV_HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"


def tsv_word(block: int, paragraph: int, line: int, conf: float, text: str) -> str:
    return f"5\t1\t{block}\t{paragraph}\t{line}\t1\t0\t0\t10\t10\t{conf}\t{text}"


# --- TSV parsing ---------------------------------------------------------------------------


def test_tsv_words_become_lines_and_paragraphs() -> None:
    tsv = "\n".join(
        [
            TSV_HEADER,
            "1\t1\t0\t0\t0\t0\t0\t0\t2480\t3508\t-1\t",
            tsv_word(1, 1, 1, 90, "Birinci"),
            tsv_word(1, 1, 1, 80, "satır"),
            tsv_word(1, 1, 2, 70, "ikinci"),
            tsv_word(1, 2, 1, 60, "Yeni"),
            tsv_word(2, 1, 1, 50, "blok"),
        ]
    )
    page = ocr.parse_tsv(tsv)
    assert page.lines == ["Birinci satır", "ikinci", "", "Yeni", "", "blok"]
    weights = {"Birinci": 90, "satır": 80, "ikinci": 70, "Yeni": 60, "blok": 50}
    expected = sum(conf * len(word) for word, conf in weights.items()) / sum(map(len, weights))
    assert page.confidence == pytest.approx(expected)


@pytest.mark.parametrize(
    "row",
    [
        tsv_word(1, 1, 1, -1, "gizli"),  # not a word
        tsv_word(1, 1, 1, 90, "   "),
        "5\t1\t1\t1\t1\t1\t0\t0\t10\t10\tnan-ish\tkelime",
        "5\t1\t1\t1",
        "4\t1\t1\t1\t1\t0\t0\t0\t10\t10\t95\tsatir",
    ],
)
def test_tsv_rows_that_are_not_words_are_skipped(row: str) -> None:
    assert ocr.parse_tsv(f"{TSV_HEADER}\n{row}") == ocr.OcrPage(lines=[], confidence=None)


def test_tsv_confidence_is_clamped_to_0_100() -> None:
    page = ocr.parse_tsv("\n".join([TSV_HEADER, tsv_word(1, 1, 1, 250, "a"), tsv_word(1, 1, 1, 0, "b")]))
    assert page.confidence == 50


# --- engine failures ----------------------------------------------------------------------


def test_missing_tesseract_fails_the_job_instead_of_skipping_pages(monkeypatch, real_ocr_engine, tmp_path: Path) -> None:
    monkeypatch.setattr(ocr, "TESSERACT", "justbot-no-such-tesseract")
    with pytest.raises(ParseError) as caught:
        ocr.ocr_image(str(tmp_path / "page.png"), 300)
    assert caught.value.code == "ocr_failed"


def test_tesseract_error_exit_loses_only_the_page(monkeypatch, real_ocr_engine, tmp_path: Path) -> None:
    monkeypatch.setattr(ocr, "TESSERACT", sys.executable)  # "python page.png ..." exits non-zero
    assert ocr.ocr_image(str(tmp_path / "page.png"), 300) is None


def test_engine_over_its_time_is_killed_and_loses_the_page(monkeypatch, real_ocr_engine, tmp_path: Path) -> None:
    # "python page.png ..." runs the "image" as a script that hangs
    monkeypatch.setattr(ocr, "TESSERACT", sys.executable)
    page = tmp_path / "page.png"
    page.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    started = time.monotonic()
    assert ocr.ocr_image(str(page), 300, timeout=0.5) is None
    assert time.monotonic() - started < 10


# --- integration with a stand-in engine (runs everywhere) ------------------------------------


class FakeEngine:
    def __init__(self, lines: list[str], confidence: float | None = 88.4) -> None:
        self.result = ocr.OcrPage(lines=lines, confidence=confidence)
        self.calls: list[dict] = []

    def __call__(self, path: str, dpi: int, timeout: float | None = None) -> ocr.OcrPage | None:
        with Image.open(path) as image:
            self.calls.append(
                {"path": path, "dpi": dpi, "timeout": timeout, "size": image.size, "mode": image.mode,
                 "exists": os.path.exists(path)}
            )
        return self.result


class NumberedEngine(FakeEngine):
    """A different page text on every call, so no line repeats across pages."""

    def __call__(self, path: str, dpi: int, timeout: float | None = None) -> ocr.OcrPage | None:
        super().__call__(path, dpi, timeout)
        return ocr.OcrPage(lines=[f"{LONG} {'abcdefgh'[len(self.calls)]}"], confidence=90.0)


def test_weak_page_is_read_by_ocr_and_marked(monkeypatch) -> None:
    engine = FakeEngine([LONG, "", "MADDE 2 - ikinci madde"], confidence=88.4)
    monkeypatch.setattr(ocr, "ocr_image", engine)
    document = parse_pdf(make_pdf([lines([LONG, "son."]), INK]))
    check_document(document)
    scanned = [item for item in document["blocks"] if item["page"] == 2]
    assert [item["text"] for item in scanned] == [LONG, "MADDE 2 - ikinci madde"]
    assert all(item["attrs"] == {"ocr": True, "ocr_confidence": 88} for item in scanned)
    assert all(item["attrs"] == {} for item in document["blocks"] if item["page"] == 1)
    assert document["meta"]["ocr_pages"] == 1
    assert document["meta"]["articles"] == 1
    assert len(engine.calls) == 1  # the page with a text layer is never rendered
    call = engine.calls[0]
    assert call["exists"] and call["dpi"] == 300 and call["mode"] == "L" and call["timeout"] is None
    assert abs(call["size"][0] - 612 * 300 / 72) <= 1 and abs(call["size"][1] - 792 * 300 / 72) <= 1
    assert not os.path.exists(call["path"])  # the page image is deleted after OCR


def test_a_short_real_text_layer_is_kept_when_ocr_reads_no_more(monkeypatch) -> None:
    monkeypatch.setattr(ocr, "ocr_image", FakeEngine(["Kapak sayfasi"]))
    document = parse_pdf(make_pdf([lines(["Kapak sayfası"]), lines([LONG])]))
    assert document["blocks"][0]["text"] == "Kapak sayfası"
    assert document["blocks"][0]["attrs"] == {}
    assert document["meta"]["ocr_pages"] == 0
    assert document["meta"]["warnings"] == []  # short is not unreadable


def test_low_confidence_page_is_counted_and_warned(monkeypatch) -> None:
    monkeypatch.setattr(ocr, "ocr_image", FakeEngine([LONG], confidence=41.0))
    document = parse_pdf(make_pdf([INK]))
    assert document["meta"]["ocr_low_confidence_pages"] == 1
    assert {"ocr_low_confidence", "poorly_structured"} <= set(document["meta"]["warnings"])
    assert document["blocks"][0]["attrs"] == {"ocr": True, "ocr_confidence": 41}


def test_huge_page_box_is_rendered_within_the_pixel_cap(monkeypatch) -> None:
    engine = FakeEngine([LONG])
    monkeypatch.setattr(ocr, "ocr_image", engine)
    parse_pdf(make_pdf([INK], mediabox=(0, 0, 5000, 5000)))
    width, height = engine.calls[0]["size"]
    assert width * height <= OCR_MAX_PIXELS * 1.01
    assert engine.calls[0]["dpi"] < 300


def test_scanned_pages_that_ocr_reads_nothing_from_fail_as_ocr_failed(monkeypatch) -> None:
    monkeypatch.setattr(ocr, "ocr_image", FakeEngine([]))
    with pytest.raises(ParseError) as caught:
        parse_pdf(make_pdf([INK, INK]))
    assert caught.value.code == "ocr_failed"


def test_missing_engine_fails_the_whole_document(monkeypatch) -> None:
    def missing(path: str, dpi: int, timeout: float | None = None) -> ocr.OcrPage:
        raise ParseError("ocr_failed")

    monkeypatch.setattr(ocr, "ocr_image", missing)
    with pytest.raises(ParseError) as caught:
        parse_pdf(make_pdf([lines([LONG]), INK]))
    assert caught.value.code == "ocr_failed"


def test_engine_failing_on_one_page_keeps_the_other_pages(monkeypatch) -> None:
    monkeypatch.setattr(ocr, "ocr_image", lambda path, dpi, timeout=None: None)
    document = parse_pdf(make_pdf([lines([LONG]), INK, lines([LONG + " iki"])]))
    assert [item["page"] for item in document["blocks"]] == [1, 3]
    assert document["meta"]["warnings"] == ["pages_without_text"]  # not "ocr_incomplete": time was not the cause


def test_tables_on_a_weak_page_are_kept_and_not_ocred(monkeypatch) -> None:
    engine = FakeEngine([LONG, LONG + " iki"])
    monkeypatch.setattr(ocr, "ocr_image", engine)
    grid = Grid(72, 700, [120, 120], 20, [["Not", "Puan"], ["AA", "4,00"], ["BA", "3,50"]])
    document = parse_pdf(make_pdf([[grid]]))
    assert engine.calls == []
    assert document["meta"]["tables"] == 1
    assert document["blocks"][0]["type"] == "table"


def test_ocr_stops_at_its_budget_and_says_so(monkeypatch) -> None:
    engine = NumberedEngine([])
    monkeypatch.setattr(ocr, "ocr_image", engine)
    monkeypatch.setenv(pdf_module.OCR_BUDGET_ENV, "60")
    clock = iter([1000.0, 1000.0, 1059.0, 1061.0, 1062.0])
    monkeypatch.setattr(pdf_module.time, "monotonic", lambda: next(clock))
    document = parse_pdf(make_pdf([INK, INK, INK]))
    assert len(engine.calls) == 2  # the third page is past the budget
    assert engine.calls[0]["timeout"] == pytest.approx(60) and engine.calls[1]["timeout"] == pytest.approx(1)
    meta = document["meta"]
    assert meta["ocr_pages"] == 2
    assert {"ocr_incomplete", "pages_without_text"} <= set(meta["warnings"])


def test_engine_killed_by_the_budget_is_reported_as_incomplete(monkeypatch) -> None:
    monkeypatch.setattr(ocr, "ocr_image", lambda path, dpi, timeout=None: None)
    monkeypatch.setenv(pdf_module.OCR_BUDGET_ENV, "60")
    clock = iter([1000.0, 1000.0, 1061.0])  # the engine on the last page outlives the budget
    monkeypatch.setattr(pdf_module.time, "monotonic", lambda: next(clock))
    document = parse_pdf(make_pdf([lines([LONG]), INK]))
    assert "ocr_incomplete" in document["meta"]["warnings"]


@pytest.mark.parametrize("raw", ["", "abc", "-5", "1.5"])
def test_budget_is_off_without_a_whole_number_of_seconds(monkeypatch, raw: str) -> None:
    engine = FakeEngine([LONG])
    monkeypatch.setattr(ocr, "ocr_image", engine)
    monkeypatch.setenv(pdf_module.OCR_BUDGET_ENV, raw)
    parse_pdf(make_pdf([INK]))
    assert engine.calls[0]["timeout"] is None


# --- quality report -------------------------------------------------------------------------


def paragraphs(count: int, text: str = "metin") -> list[dict]:
    return [block("paragraph", f"{text} {n}") for n in range(count)]


def test_quality_counts_articles_but_not_inside_tables() -> None:
    blocks = [block("paragraph", "MADDE 1 - a"), block("paragraph", "Madde 2 b"), block("table", "MADDE 3 | x")]
    assert quality.summarize(blocks, set(), pages=1)["articles"] == 2


@pytest.mark.parametrize(
    ("blocks", "warnings", "kwargs", "weak"),
    [
        (paragraphs(9), set(), {"pages": 3}, False),  # short: no structure needed
        (paragraphs(10), set(), {"pages": 3}, True),  # long, no headings, no articles
        (paragraphs(9) + [block("heading", "BÖLÜM")], set(), {"pages": 3}, False),
        (paragraphs(9) + [block("paragraph", "MADDE 1 - x")], set(), {"pages": 3}, False),
        (paragraphs(2), set(), {"pages": 3, "unreadable_pages": 1}, False),  # one bad page is not enough
        (paragraphs(2), set(), {"pages": 3, "unreadable_pages": 1, "ocr_pages": 1}, True),
        (paragraphs(2), set(), {"pages": 4, "ocr_pages": 3}, True),  # mostly scanned
        (paragraphs(2), set(), {"pages": 4, "ocr_pages": 2}, False),
        (paragraphs(12), set(), {"pages": None}, True),  # DOCX/HTML/Markdown are judged too
        (paragraphs(12), set(), {"pages": None, "judge_structure": False}, False),  # plain text is not
        (paragraphs(2), set(), {"pages": 4, "ocr_pages": 1, "low_confidence_pages": 1}, True),
        (paragraphs(2), set(), {"pages": None}, False),  # text files have no pages
    ],
)
def test_poorly_structured_suggestion(blocks, warnings, kwargs, weak) -> None:
    meta = quality.summarize(blocks, warnings, **kwargs)
    assert ("poorly_structured" in meta["warnings"]) is weak
    check_document({"blocks": blocks, "meta": meta})


# --- the real engine (parser test image, CI) ------------------------------------------------


@pytest.mark.ocr
def test_scanned_turkish_page_is_read_with_tesseract() -> None:
    document = parse_pdf(scanned_pdf([SCAN]))
    check_document(document)
    text = "\n".join(item["text"] for item in document["blocks"])
    for word in ("BİRİNCİ BÖLÜM", "Öğrencilerin", "çift", "başvuru", "şartları", "Şişli", "Iğdır", "Gümüşhane"):
        assert word in text
    assert all(item["attrs"]["ocr"] is True and item["attrs"]["ocr_confidence"] >= 80 for item in document["blocks"])
    assert document["blocks"][0]["type"] == "heading"
    meta = document["meta"]
    assert (meta["pages"], meta["ocr_pages"], meta["ocr_low_confidence_pages"], meta["articles"]) == (1, 1, 0, 1)
    assert meta["warnings"] == ["poorly_structured"]  # every page scanned


@pytest.mark.ocr
def test_only_the_scanned_page_of_a_mixed_document_is_ocred() -> None:
    data = scanned_pdf([lines([LONG, "son."]), SCAN, [Text(72, 700, "Üçüncü sayfa: " + LONG)]], text_pages=(0, 2))
    document = parse_pdf(data)
    by_page = {item["page"]: item["attrs"].get("ocr", False) for item in document["blocks"]}
    assert by_page == {1: False, 2: True, 3: False}
    assert document["meta"]["ocr_pages"] == 1
    assert "poorly_structured" not in document["meta"]["warnings"]


@pytest.mark.ocr
def test_badly_blurred_scan_is_low_confidence() -> None:
    document = parse_pdf(scanned_pdf([SCAN * 5], blur=6.0))
    assert document["meta"]["ocr_low_confidence_pages"] == 1
    assert {"ocr_low_confidence", "poorly_structured"} <= set(document["meta"]["warnings"])


@pytest.mark.ocr
def test_unreadable_scan_fails_as_ocr_failed() -> None:
    with pytest.raises(ParseError) as caught:
        parse_pdf(scanned_pdf([SCAN], blur=12.0))
    assert caught.value.code == "ocr_failed"


@pytest.mark.ocr
@pytest.mark.posix
def test_real_child_ocrs_under_the_production_limits(tmp_path: Path) -> None:
    """Tesseract runs inside the job's rlimits, empty environment and private temp directory."""
    from app.runner import run_child

    outcome = run_child("pdf", scanned_pdf([SCAN, SCAN]), Limits(), str(tmp_path))
    assert outcome.ok, outcome.code
    assert outcome.document["meta"]["ocr_pages"] == 2
    assert any("Öğrencilerin" in item["text"] for item in outcome.document["blocks"])
    assert list(tmp_path.iterdir()) == []  # the job's directory, page images included, is gone



@pytest.mark.ocr
@pytest.mark.posix
def test_long_scan_returns_what_ocr_read_instead_of_timing_out(tmp_path: Path) -> None:
    """More scanned pages than the deadline allows: the job still succeeds, with ocr_incomplete."""
    from app.runner import run_child

    dense = [[f"MADDE {p} - (1) {LONG} {n} {'abcdefghijkl'[p]}" for n in range(40)] for p in range(12)]
    outcome = run_child("pdf", scanned_pdf(dense), Limits(timeout_seconds=6), str(tmp_path))
    assert outcome.ok, outcome.code
    meta = outcome.document["meta"]
    assert 0 < meta["ocr_pages"] < 12
    assert {"ocr_incomplete", "pages_without_text", "poorly_structured"} <= set(meta["warnings"])


SYNTHETIC = Path(__file__).parent / "fixtures" / "synthetic"


@pytest.mark.ocr
def test_scanned_fixture_matches_its_ocr_snapshot() -> None:
    """Golden OCR output, tied to the Tesseract version in the image: a version bump shows up here."""
    document = parse_pdf((SYNTHETIC / "taranmis-yonerge-ornegi.pdf").read_bytes())
    check_document(document)
    snapshot = SYNTHETIC / "taranmis-yonerge-ornegi.snapshot.json"
    rendered = json.dumps(document, ensure_ascii=False, indent=1) + "\n"
    if os.environ.get("PARSER_UPDATE_SNAPSHOTS") == "1":
        snapshot.write_text(rendered, encoding="utf-8", newline="\n")
    assert rendered == snapshot.read_text(encoding="utf-8")
    text = "\n".join(item["text"] for item in document["blocks"])
    assert "Öğrenciler ders kaydını" in text and "Şişli ve Davutpaşa" in text


def test_unreadable_pages_are_warned() -> None:
    assert quality.summarize([], set(), pages=2, unreadable_pages=1)["warnings"] == ["pages_without_text"]
