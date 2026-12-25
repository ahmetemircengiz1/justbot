# covers: ING-030, ING-031, ING-033, ING-034, ING-035, ING-038
"""Chunking never loses text, never exceeds its limits, and never raises (Spec 02 section 4)."""

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from app.services.content.chunking import (
    FIXED_TOKENS,
    MAX_ARTICLE_TOKENS,
    MAX_TOKENS,
    chunk_document,
    count_tokens,
)
from app.services.text.normalize import normalize_text

WORDS = st.sampled_from(
    ["MADDE", "Madde", "GEÇİCİ", "EK", "1", "12", "–", "-", ":", ".", "(1)", "(2)", "a)", "b)", "Amaç", "öğrenci",
     "kayıt", "BİRİNCİ", "BÖLÜM", "?", "|", "---", "\n", "\n\n", "EK-1", "Soru", "yükseköğretim", "ş" * 40]
)
TEXT = st.one_of(st.lists(WORDS, min_size=1, max_size=60).map(" ".join), st.text(min_size=1, max_size=300))
TABLE = st.lists(st.lists(st.sampled_from(["a", "bb", "uzun hücre metni", "", "4,00"]), min_size=2, max_size=4), min_size=2, max_size=60).map(
    lambda rows: "\n".join(["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * len(rows[0]), *("| " + " | ".join(row) + " |" for row in rows[1:])])
)
BLOCK = st.one_of(
    st.builds(lambda text, page: {"type": "paragraph", "level": None, "text": text, "page": page, "attrs": {}}, TEXT, st.none() | st.integers(1, 9)),
    st.builds(lambda text, level: {"type": "heading", "level": level, "text": text, "page": None, "attrs": {}}, TEXT, st.integers(1, 4)),
    st.builds(lambda text: {"type": "list", "level": None, "text": text, "page": None, "attrs": {}}, TEXT),
    st.builds(lambda text: {"type": "table", "level": None, "text": text, "page": 2, "attrs": {}}, TABLE),
    st.builds(lambda n, text: {"type": "paragraph", "level": None, "text": f"MADDE {n} – (1) {text}", "page": None, "attrs": {}}, st.integers(1, 30), TEXT),
    st.builds(lambda n: {"type": "paragraph", "level": None, "text": " ".join(["(%d) Uzun fıkra metni burada yazıyor." % n] * 60), "page": None, "attrs": {}}, st.integers(1, 9)),
)
DOCUMENTS = st.lists(BLOCK, min_size=1, max_size=30)


def _squeezed(text: str) -> str:
    return "".join(text.split())


def _check(blocks: list[dict], strategy: str) -> None:
    chunks = chunk_document(blocks, title="Belge", strategy=strategy)
    source = "".join(_squeezed(normalize_text(item["text"])) for item in blocks)
    rebuilt = "".join(_squeezed(chunk.text[chunk.overlap_chars :]) for chunk in chunks)
    assert rebuilt == source  # nothing lost, nothing added beyond the marked overlaps
    for chunk in chunks:
        limit = {"article": MAX_ARTICLE_TOKENS, "window": FIXED_TOKENS}.get(chunk.kind, MAX_TOKENS)
        assert chunk.token_count == count_tokens(chunk.text) <= limit
        assert chunk.text.strip()
        assert not chunk.text[chunk.overlap_chars :][:1].isspace()  # the overlap covers its separator too
        assert (chunk.article_no is not None) == (chunk.kind == "article")
        assert chunk.page_from is None or chunk.page_from <= chunk.page_to
    assert [chunk.ordinal for chunk in chunks] == list(range(len(chunks)))


@given(DOCUMENTS)
@example([{"type": "paragraph", "level": None, "text": "MADDE 1 –", "page": None, "attrs": {}}] * 2)
def test_structured_chunking_keeps_all_text_within_limits(blocks: list[dict]) -> None:
    _check(blocks, "structured")


@given(DOCUMENTS)
def test_fixed_chunking_keeps_all_text_within_limits(blocks: list[dict]) -> None:
    _check(blocks, "fixed")


@given(st.lists(st.builds(lambda kind, text, level, page: {"type": kind, "level": level, "text": text, "page": page, "attrs": {}},
                          st.sampled_from(["heading", "paragraph", "list", "table", "article"]), st.text(max_size=400),
                          st.none() | st.integers(0, 9), st.none() | st.integers(1, 100_000)), max_size=20),
       st.text(max_size=300))
def test_any_checked_blocks_and_title_never_raise(blocks: list[dict], title: str) -> None:
    for strategy in ("structured", "fixed"):
        chunk_document(blocks, title=title, strategy=strategy)


@given(DOCUMENTS)
def test_fixed_windows_name_the_articles_the_structured_chunks_have(blocks: list[dict]) -> None:
    """EVL-064: a window's articles are the structured strategy's, so both levels of the DOE's
    chunking factor are scored against the same golden labels."""
    structured = chunk_document(blocks, title="Belge")
    fixed = chunk_document(blocks, title="Belge", strategy="fixed")
    assert {a for chunk in fixed for a in chunk.articles} == {c.article_no for c in structured if c.article_no}
    assert all(len(set(chunk.articles)) == len(chunk.articles) for chunk in fixed)
    assert all(chunk.articles == () for chunk in structured)
