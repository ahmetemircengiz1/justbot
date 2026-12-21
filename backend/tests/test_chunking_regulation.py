# covers: ING-030, ING-031, ING-032, ING-036, ING-038, EVL-064
"""Regulations are chunked article by article (open YTU documents as fixtures)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.content.chunking import MAX_ARTICLE_TOKENS, MAX_TOKENS, chunk_document

FIXTURES = Path(__file__).resolve().parents[2] / "parser" / "tests" / "fixtures" / "ytu"


def _chunks(name: str, title: str = "Belge"):
    document = json.loads((FIXTURES / f"{name}.snapshot.json").read_text(encoding="utf-8"))
    return chunk_document(document["blocks"], title=title)


def _articles(chunks) -> list[str]:
    seen: list[str] = []
    for chunk in chunks:
        if chunk.article_no and (not seen or seen[-1] != chunk.article_no):
            seen.append(chunk.article_no)
    return seen


def test_advising_directive_has_its_eight_articles_with_titles() -> None:
    chunks = _chunks("akademik-danismanlik-yonergesi", "YTÜ Akademik Danışmanlık Yönergesi")
    assert _articles(chunks) == [str(n) for n in range(1, 9)]
    first = next(chunk for chunk in chunks if chunk.article_no == "1")
    assert first.context_header == "YTÜ Akademik Danışmanlık Yönergesi › MADDE 1 – Amaç ve Kapsam"
    assert first.text.startswith("Amaç ve Kapsam\n\nMADDE 1- (1) Bu Yönergenin amacı")
    assert all(chunk.article_no in (None, *map(str, range(1, 9))) for chunk in chunks)


def test_exam_directive_reads_inline_titles_and_splits_long_articles() -> None:
    chunks = _chunks("sinav-yonergesi", "Sınav Yönergesi")
    assert _articles(chunks) == ["1", "2", "3", "4", "5", "6"]
    headers = [chunk.context_header for chunk in chunks if chunk.article_no == "4"]
    assert headers[0] == "Sınav Yönergesi › MADDE 4 – Yöntem"
    assert headers[1:] and all(header == "Sınav Yönergesi › MADDE 4 (devam) – Yöntem" for header in headers[1:])
    assert all(chunk.token_count <= MAX_ARTICLE_TOKENS for chunk in chunks)
    # The forms after "EK-1" are not part of article 6.
    assert not any(chunk.article_no and "EK- 1 Sınav Yoklama Tutanağı" in chunk.text for chunk in chunks)
    assert any(chunk.article_no is None and "EK- 1 Sınav Yoklama Tutanağı" in chunk.text for chunk in chunks)


def test_transfer_directive_keeps_the_numbers_the_document_prints() -> None:
    articles = _articles(_chunks("gecis-cift-anadal-yan-dal-yonergesi-2026"))
    # The 2026 directive itself prints "MADDE 13" where 15 is meant; chunks cite what it says.
    assert articles[:16] == [*map(str, range(1, 15)), "13", "16"]
    assert articles[-1] == "61" and len(articles) == 61  # the parser counts 61 article starts too


def test_section_markers_become_the_heading_path() -> None:
    blocks = [
        _block("BİRİNCİ BÖLÜM"), _block("Amaç, Kapsam ve Tanımlar", "heading"), _block("Amaç"),
        _block("MADDE 1 – (1) Bu yönetmeliğin amacı sınavları düzenlemektir."),
        _block("Kapsam"), _block("MADDE 2 – (1) Bu yönetmelik tüm öğrencileri kapsar."),
        _block("İKİNCİ BÖLÜM"), _block("Sınavlar"), _block("MADDE 3 – (1) Sınavlar yazılı yapılır."),
    ]
    chunks = chunk_document(blocks, title="Yönetmelik")
    assert [(chunk.article_no, chunk.context_header) for chunk in chunks] == [
        ("1", "Yönetmelik › BİRİNCİ BÖLÜM – Amaç, Kapsam ve Tanımlar › MADDE 1 – Amaç"),
        ("2", "Yönetmelik › BİRİNCİ BÖLÜM – Amaç, Kapsam ve Tanımlar › MADDE 2 – Kapsam"),
        ("3", "Yönetmelik › İKİNCİ BÖLÜM – Sınavlar › MADDE 3"),  # the line after a marker names the chapter
    ]
    assert chunks[0].heading_path == ("BİRİNCİ BÖLÜM – Amaç, Kapsam ve Tanımlar",)


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("MADDE 12 – (1) Metin.", "12"), ("Madde 12- Metin.", "12"), ("MADDE 12. Metin.", "12"),
        ("Article 12 Purpose", "12"), ("GEÇİCİ MADDE 1 – (1) Metin.", "GEÇİCİ 1"), ("Geçici Madde 2- Metin", "GEÇİCİ 2"),
        ("EK MADDE-1 (1) Metin", "EK 1"), ("Madde 4:Yöntem", "4"), ("MADDE 7/A – Metin", "7/A"), ("MADDE 9", "9"),
    ],
)
def test_article_patterns(text: str, number: str) -> None:
    chunks = chunk_document([_block(text), _block("MADDE 99 – Son.")], title="")
    assert chunks[0].article_no == number


@pytest.mark.parametrize("text", ["Madde 5 uyarınca işlem yapılır.", "maddeler aşağıdadır", "MADDE12345 – x", "Bu madde 3 kez"])
def test_text_that_only_mentions_an_article_is_not_one(text: str) -> None:
    chunks = chunk_document([_block("MADDE 1 – Bir."), _block(text), _block("MADDE 2 – İki.")], title="")
    assert [chunk.article_no for chunk in chunks] == ["1", "2"]  # no third article
    assert any(text in chunk.text for chunk in chunks)  # kept (a short line may title the next article)


def test_short_articles_are_never_merged() -> None:
    blocks = [_block(f"MADDE {n} – (1) Kısa.") for n in range(1, 6)]
    assert [chunk.article_no for chunk in chunk_document(blocks, title="")] == ["1", "2", "3", "4", "5"]


def test_a_long_article_is_split_at_paragraph_marks_first() -> None:
    paragraph = " ".join(["Öğrenci kayıt yenileme işlemlerini süresi içinde yapar."] * 40)
    text = "MADDE 7 – (1) " + paragraph + " (2) " + paragraph + " (3) " + paragraph
    chunks = chunk_document([_block("Kayıt"), _block(text), _block("MADDE 8 – Son.")], title="Y")
    pieces = [chunk for chunk in chunks if chunk.article_no == "7"]
    assert len(pieces) == 3 and all(chunk.token_count <= MAX_ARTICLE_TOKENS for chunk in pieces)
    assert pieces[1].text.startswith("(2) ") and pieces[2].text.startswith("(3) ")
    assert [chunk.context_header for chunk in pieces] == ["Y › MADDE 7 – Kayıt", "Y › MADDE 7 (devam) – Kayıt", "Y › MADDE 7 (devam) – Kayıt"]


def test_a_single_article_document_is_ordinary_text() -> None:
    chunks = chunk_document([_block("MADDE 1 – Tek madde."), _block("Açıklama.")], title="")
    assert all(chunk.article_no is None for chunk in chunks) and all(chunk.token_count <= MAX_TOKENS for chunk in chunks)


def _block(text: str, kind: str = "paragraph", page: int | None = None, level: int | None = None) -> dict:
    return {"type": kind, "level": level if level is not None else (1 if kind == "heading" else None), "text": text, "page": page, "attrs": {}}


def test_an_article_between_500_and_700_tokens_stays_whole() -> None:
    text = "MADDE 3 – (1) " + " ".join(["Öğrenci kayıt yenileme işlemlerini süresi içinde yapar."] * 40)
    chunks = chunk_document([_block(text), _block("MADDE 4 – Son.")], title="")
    assert MAX_TOKENS < chunks[0].token_count <= MAX_ARTICLE_TOKENS
    assert [chunk.article_no for chunk in chunks] == ["3", "4"]


@pytest.mark.parametrize(
    "before",
    ["(Değişik: 09.01.2024 Senato)", "Önceki maddenin son cümlesi.", "liste devam ediyor,", "a) bent metni"],
)
def test_lines_that_are_not_titles_stay_with_the_previous_article(before: str) -> None:
    chunks = chunk_document([_block("MADDE 1 – Bir."), _block(before), _block("MADDE 2 – (1) İki.")], title="")
    assert [chunk.context_header for chunk in chunks] == ["MADDE 1", "MADDE 2"]
    assert chunks[0].text.endswith(before) and chunks[1].text.startswith("MADDE 2")


@pytest.mark.parametrize(
    ("text", "header"),
    [("MADDE 1 – Bir.", "MADDE 1"), ("Madde 2: Kapsam", "MADDE 2 – Kapsam"), ("MADDE 3 – " + "çok " * 11 + "kelime", "MADDE 3")],
)
def test_inline_titles_are_short_and_unpunctuated(text: str, header: str) -> None:
    assert chunk_document([_block(text), _block("MADDE 9 – Son.")], title="")[0].context_header == header


def _headers(blocks: list[dict]) -> list[tuple[str | None, str]]:
    return [(chunk.article_no, chunk.context_header) for chunk in chunk_document(blocks, title="Y")]


def test_ordinary_lines_starting_with_bolum_are_titles_not_section_markers() -> None:
    blocks = [_block("MADDE 1 – Bir."), _block("Bölüm başkanı"), _block("MADDE 2 – (1) Başkan seçilir."),
              _block("Yürürlük"), _block("MADDE 3 – (1) Yürürlüğe girer.")]
    assert _headers(blocks) == [("1", "Y › MADDE 1"), ("2", "Y › MADDE 2 – Bölüm başkanı"), ("3", "Y › MADDE 3 – Yürürlük")]


def test_an_article_reference_inside_an_article_is_not_an_annex() -> None:
    blocks = [_block("MADDE 1 – Bir."), _block("MADDE 2 – (1) Başvuru yapılır."), _block("Ek-1'deki form doldurulur."),
              _block("(2) Başvuru değerlendirilir.")]
    chunks = chunk_document(blocks, title="Y")
    assert [chunk.article_no for chunk in chunks] == ["1", "2"] and "(2) Başvuru" in chunks[1].text


def test_a_section_name_right_before_an_article_is_not_its_title() -> None:
    blocks = [_block("MADDE 1 – Bir."), _block("İKİNCİ BÖLÜM"), _block("Genel Hükümler"), _block("MADDE 5 – (1) Metin.")]
    assert _headers(blocks)[1] == ("5", "Y › İKİNCİ BÖLÜM – Genel Hükümler › MADDE 5")


def test_a_body_line_with_numbers_is_not_pulled_as_the_next_title() -> None:
    blocks = [_block("MADDE 3 – (1) Metin."), _block("Senato Kararı 2020/5"), _block("MADDE 4 – (1) Metin.")]
    chunks = chunk_document(blocks, title="Y")
    assert chunks[0].text.endswith("Senato Kararı 2020/5") and chunks[1].context_header == "Y › MADDE 4"


def test_table_of_contents_lines_are_not_articles() -> None:
    toc = [_block("İÇİNDEKİLER", "heading"), _block("MADDE 1 – Amaç"), _block("MADDE 2 – Kapsam"), _block("MADDE 3 – Tanımlar ........ 4")]
    body = [_block("Amaç"), _block("MADDE 1 – (1) Amaç metni."), _block("Kapsam"), _block("MADDE 2 – (1) Kapsam metni."),
            _block("Tanımlar"), _block("MADDE 3 – (1) Tanım metni.")]
    chunks = chunk_document(toc + body, title="Y")
    assert [chunk.article_no for chunk in chunks if chunk.article_no] == ["1", "2", "3"]
    assert chunks[0].article_no is None and "MADDE 2 – Kapsam" in chunks[0].text


def test_kisim_and_bolum_nest_in_the_heading_path() -> None:
    blocks = [
        _block("BİRİNCİ KISIM"), _block("Genel"), _block("BİRİNCİ BÖLÜM"), _block("Amaç ve Kapsam"), _block("Amaç"),
        _block("MADDE 1 – (1) Metin."), _block("İKİNCİ BÖLÜM"), _block("Tanımlar"), _block("MADDE 2 – (1) Metin."),
        _block("İKİNCİ KISIM"), _block("Özel"), _block("Kayıt"), _block("MADDE 3 – (1) Metin."),
    ]
    assert _headers(blocks) == [
        ("1", "Y › BİRİNCİ KISIM – Genel › BİRİNCİ BÖLÜM – Amaç ve Kapsam › MADDE 1 – Amaç"),
        ("2", "Y › BİRİNCİ KISIM – Genel › İKİNCİ BÖLÜM – Tanımlar › MADDE 2"),
        ("3", "Y › İKİNCİ KISIM – Özel › MADDE 3 – Kayıt"),
    ]


def test_the_closing_short_articles_in_a_row_are_articles() -> None:
    blocks = [_block("Yürürlük"), _block("MADDE 9 – (1) Bu Yönerge yayımı tarihinde yürürlüğe girer."),
              _block("Yürütme"), _block("MADDE 10 – (1) Bu Yönergeyi Rektör yürütür.")]
    assert [chunk.article_no for chunk in chunk_document(blocks, title="")] == ["9", "10"]
    assert [chunk.article_no for chunk in chunk_document(blocks[1::2], title="")] == ["9", "10"]


def test_a_single_contents_line_with_dot_leaders_is_not_an_article() -> None:
    blocks = [_block("MADDE 1 – Amaç ............ 3"), _block("Amaç"), _block("MADDE 1 – (1) Metin."), _block("MADDE 2 – (1) Metin.")]
    chunks = chunk_document(blocks, title="")
    assert [chunk.article_no for chunk in chunks] == [None, "1", "2"]


@pytest.mark.parametrize(
    "before",
    ["Birinci Bölüm", "bu satır başlık olmak için fazla uzun ve on bir kelimeden oluşuyor bence de"],
)
def test_title_rules_for_plain_lines(before: str) -> None:
    chunks = chunk_document([_block("MADDE 1 – Bir."), _block(before), _block("MADDE 2 – (1) İki.")], title="")
    title_case = before == "Birinci Bölüm"
    assert chunks[1].context_header == ("MADDE 2 – Birinci Bölüm" if title_case else "MADDE 2")  # not a marker either way
    assert chunks[1].heading_path == ()


def test_an_annex_line_ending_in_a_period_is_body_text() -> None:
    blocks = [_block("MADDE 1 – Bir."), _block("MADDE 2 – (1) Başvuru."), _block("EK-1 Form doldurulur."), _block("(2) Son.")]
    assert [chunk.article_no for chunk in chunk_document(blocks, title="")] == ["1", "2"]


def test_a_fixed_window_records_the_articles_its_text_comes_from() -> None:
    """A DOE run at A -1 (fixed 512 tokens) names its sources by the same articles as the
    structured chunks, so recall reads the same golden labels (Spec 06 section 8)."""
    document = json.loads((FIXTURES / "akademik-danismanlik-yonergesi.snapshot.json").read_text(encoding="utf-8"))
    structured = chunk_document(document["blocks"], title="Belge")
    fixed = chunk_document(document["blocks"], title="Belge", strategy="fixed")
    assert all(chunk.articles == () for chunk in structured)
    order = _articles(structured)
    assert {a for chunk in fixed for a in chunk.articles} == set(order)
    flat = [a for chunk in fixed for a in chunk.articles]
    assert [a for n, a in enumerate(flat) if n == 0 or flat[n - 1] != a] == order  # reading order
    assert any(len(chunk.articles) > 1 for chunk in fixed)  # short articles share a window
