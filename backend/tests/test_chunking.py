# covers: ING-033, ING-034, ING-035, ING-036, ING-037, ING-038, ING-053
"""Chunking of ordinary text, tables, FAQs, and the fixed-window strategy."""

from __future__ import annotations

import pytest

from app.services.content import chunking
from app.services.content.chunking import FIXED_TOKENS, MAX_TOKENS, TARGET_TOKENS, chunk_document, count_tokens
from app.services.text.normalize import fold


def block(text: str, kind: str = "paragraph", page: int | None = None, level: int | None = None) -> dict:
    return {"type": kind, "level": level if level is not None else (1 if kind == "heading" else None), "text": text, "page": page, "attrs": {}}


SENTENCE = "Öğrenciler kayıt yenileme işlemlerini akademik takvimde belirtilen süre içinde yapar."


def test_token_estimate() -> None:
    assert count_tokens("") == 0
    assert count_tokens("a bb ccc dddd") == 4
    assert count_tokens("eeeee") == 2 and count_tokens("yükseköğretim") == 4
    assert count_tokens("Madde 1: (a)") == 2 + 1 + 1 + 1 + 1 + 1
    assert count_tokens("bir iki") == count_tokens("bir") + count_tokens("iki")  # additive over whitespace


def test_sections_follow_headings_and_pack_towards_the_target() -> None:
    blocks = [block("Kayıt", "heading", level=1), *[block(SENTENCE) for _ in range(40)], block("Burs", "heading", level=2), block(SENTENCE)]
    chunks = chunk_document(blocks, title="Rehber")
    kayit = [chunk for chunk in chunks if chunk.heading_path == ("Kayıt",)]
    assert len(kayit) >= 2 and all(chunk.token_count <= MAX_TOKENS for chunk in chunks)
    assert all(chunk.token_count >= TARGET_TOKENS for chunk in kayit[:-1])
    assert chunks[-1].heading_path == ("Kayıt", "Burs") and chunks[-1].context_header == "Rehber › Kayıt › Burs"
    assert kayit[0].text.startswith("Kayıt\n\n")


def test_each_piece_after_the_first_repeats_the_last_sentence() -> None:
    chunks = chunk_document([block(f"{n}. cümle burada yazıyor ve devam ediyor. " * 3 + f"Son {n}.") for n in range(60)], title="")
    assert len(chunks) > 2
    for before, after in zip(chunks, chunks[1:]):
        assert after.overlap_chars > 0
        repeated = after.text[: after.overlap_chars].strip()
        assert before.text.endswith(repeated)


def test_a_heading_of_a_higher_level_closes_deeper_sections() -> None:
    blocks = [block("A", "heading", level=1), block("a1", "heading", level=2), block("x."), block("B", "heading", level=1), block("y.")]
    assert [chunk.heading_path for chunk in chunk_document(blocks, title="")] == [("A", "a1"), ("B",)]


def test_headings_without_text_go_with_the_next_section() -> None:
    blocks = [block("Ekler", "heading", level=1), block("EK-1 Form", "heading", level=2), block("Formu doldurun.")]
    chunks = chunk_document(blocks, title="")
    assert len(chunks) == 1 and chunks[0].text == "Ekler\n\nEK-1 Form\n\nFormu doldurun."


TABLE = "| Not | Katsayı |\n| --- | --- |\n" + "\n".join(f"| AA{n} | 4,00 açıklama metni burada |" for n in range(200))


def test_tables_are_apart_and_split_into_row_groups_with_the_header() -> None:
    chunks = chunk_document([block("Notlar", "heading"), block("Giriş metni."), block(TABLE, "table"), block("Sonrası.")], title="")
    tables = [chunk for chunk in chunks if chunk.kind == "table"]
    assert len(tables) > 1 and all(chunk.token_count <= MAX_TOKENS for chunk in tables)
    assert all(chunk.text.startswith("| Not | Katsayı |\n| --- | --- |\n") for chunk in tables)
    assert tables[0].overlap_chars == 0 and all(chunk.overlap_chars == len("| Not | Katsayı |\n| --- | --- |") + 1 for chunk in tables[1:])
    assert not any("Giriş" in chunk.text for chunk in tables) and not any("Sonrası" in chunk.text for chunk in tables)


def test_a_small_table_is_one_chunk_and_takes_its_heading_as_caption() -> None:
    chunks = chunk_document([block("Harç Tablosu", "heading"), block("| a | b |\n| --- | --- |\n| 1 | 2 |", "table")], title="")
    assert [(chunk.kind, chunk.text) for chunk in chunks] == [("table", "Harç Tablosu\n\n| a | b |\n| --- | --- |\n| 1 | 2 |")]


def test_a_row_too_long_alone_is_cut_at_words() -> None:
    row = "| " + " ".join(["uzun"] * 2000) + " | x |"
    chunks = chunk_document([block("| A | B |\n| --- | --- |\n" + row, "table")], title="")
    assert chunks[0].text == "| A | B |\n| --- | --- |" and len(chunks) > 2
    assert all(chunk.token_count <= MAX_TOKENS for chunk in chunks)


def test_faq_pairs_stay_whole() -> None:
    answer = " ".join([SENTENCE] * 12)  # about 300 tokens: over a fifth of a usual chunk, under the limit
    blocks = []
    for n in range(4):
        blocks += [block(f"Soru {n}: kayıt nasıl yenilenir?", "heading"), block(answer), block("Ek bilgi.")]
    chunks = chunk_document(blocks, title="SSS")
    assert [chunk.kind for chunk in chunks] == ["faq"] * 4
    assert all(chunk.text.startswith(f"Soru {n}") and chunk.text.endswith("Ek bilgi.") for n, chunk in enumerate(chunks))
    assert all(chunk.overlap_chars == 0 for chunk in chunks)


def test_two_questions_are_not_a_faq() -> None:
    blocks = [block("Ne zaman?"), block(" ".join([SENTENCE] * 30)), block("Nerede?"), block("Burada.")]
    assert all(chunk.kind == "text" for chunk in chunk_document(blocks, title=""))


def test_fixed_strategy_windows() -> None:
    blocks = [block("Başlık", "heading"), *[block(SENTENCE, page=n // 10 + 1) for n in range(100)]]
    chunks = chunk_document(blocks, title="T", strategy="fixed")
    assert {chunk.kind for chunk in chunks} == {"window"} and all(chunk.token_count <= FIXED_TOKENS for chunk in chunks)
    assert all(chunk.article_no is None and chunk.heading_path == () for chunk in chunks)
    assert chunks[0].context_header == "T" and chunks[0].page_from == 1 and chunks[-1].page_to == 10
    with pytest.raises(ValueError):
        chunk_document(blocks, title="T", strategy="sliding")


def test_text_is_normalized_and_folded() -> None:
    chunks = chunk_document([block("İSTANBUL​ Şehri\r\nçok güzel"), block("   ")], title="Ad​ı")
    assert chunks[0].text == "İSTANBUL Şehri\nçok güzel" and chunks[0].context_header == "Adı"
    assert chunks[0].text_folded == fold(f"{chunks[0].context_header}\n{chunks[0].text}") == "adi\nistanbul sehri\ncok guzel"


def test_content_sha_changes_with_the_header_and_the_text() -> None:
    one = chunk_document([block("Metin.")], title="A")[0]
    assert one.content_sha == chunk_document([block("Metin.")], title="A")[0].content_sha
    assert one.content_sha != chunk_document([block("Metin.")], title="B")[0].content_sha
    assert one.content_sha != chunk_document([block("Metin!")], title="A")[0].content_sha
    assert one.searchable_text == "A\nMetin."


def test_pages_and_long_header_parts() -> None:
    chunks = chunk_document([block("x" * 300, "heading"), block("a.", page=3), block("b.", page=5)], title="T")
    assert chunks[0].page_from == 3 and chunks[0].page_to == 5
    assert len(chunks[0].heading_path[0]) == chunking.MAX_HEADER_PART_CHARS and chunks[0].heading_path[0].endswith("…")


def test_one_huge_word_is_cut() -> None:
    chunks = chunk_document([block("ş" * 50_000)], title="")
    assert all(chunk.token_count <= MAX_TOKENS for chunk in chunks)
    assert "".join(chunk.text[chunk.overlap_chars :] for chunk in chunks) == "ş" * 50_000


def test_a_long_last_sentence_is_not_repeated() -> None:
    long_sentence = "Uzun " + " ".join(["kelimelerden"] * 120) + " oluşan cümle."
    chunks = chunk_document([block(" ".join([SENTENCE] * 4) + " " + long_sentence) for _ in range(6)], title="")
    assert len(chunks) > 1 and all(chunk.overlap_chars == 0 for chunk in chunks)


def _faq(*blocks: dict) -> list:
    return chunk_document(list(blocks), title="")


def test_a_heading_above_the_first_question_joins_it() -> None:
    chunks = _faq(block("SSS", "heading"), block("Kayıt ne zaman?"), block("Eylülde."), block("Harç ne kadar?"),
                  block("Bin lira."), block("Burs var mı?"), block("Evet."))
    assert [chunk.text for chunk in chunks] == ["SSS\n\nKayıt ne zaman?\n\nEylülde.", "Harç ne kadar?\n\nBin lira.", "Burs var mı?\n\nEvet."]
    assert [chunk.kind for chunk in chunks] == ["faq"] * 3


def test_a_question_answered_by_a_table_is_one_chunk() -> None:
    table = "| a | b |\n| --- | --- |\n| 1 | 2 |"
    chunks = _faq(block("S1 nedir?"), block(table, "table"), block("S2 nedir?"), block("c."), block("S3 nedir?"), block("d."))
    assert chunks[0].text == f"S1 nedir?\n\n{table}"


def test_a_few_rhetorical_questions_do_not_make_a_faq() -> None:
    blocks = []
    for name in ("Kayıt", "Burs", "Yurt"):
        blocks += [block(name, "heading"), block(f"{name} neden önemli?")] + [block(SENTENCE) for _ in range(6)]
    chunks = chunk_document(blocks, title="")
    assert {chunk.kind for chunk in chunks} == {"text"} and len(chunks) == 3
