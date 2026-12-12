# covers: ING-030, ING-031, ING-032, ING-036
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
        ("3", "Yönetmelik › İKİNCİ BÖLÜM › MADDE 3 – Sınavlar"),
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
    assert [chunk.article_no for chunk in chunks] == ["1", "2"]
    assert text in chunks[0].text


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
