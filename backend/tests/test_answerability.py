# covers: RAG-050, RAG-051, ARC-042
"""Answerability gate before the LLM, and the helpful refusal."""

from __future__ import annotations

import dataclasses

import pytest

from app.config import Settings
from app.i18n.messages import answer_text
from app.services.rag.answerability import GateSettings, gate_settings, judge, refusal
from app.services.rag.rerank import RerankResult
from tests.test_rerank import candidate

GATE = GateSettings(rerank_threshold=0.1, vector_threshold=0.6)


def with_similarity(i: int, similarity: float | None, **changes):
    return dataclasses.replace(candidate(i, f"Metin {i}."), similarity=similarity, **changes)


def reranked(best: float, others: float = 0.01) -> tuple[RerankResult, list]:
    fused = [with_similarity(i, 0.9) for i in range(5)]
    scores = {c.chunk_id: others for c in fused} | {fused[2].chunk_id: best}
    return RerankResult(candidates=fused[:4], scores=scores), fused


@pytest.mark.parametrize(("best", "answerable"), [(0.0999, False), (0.1, True), (0.97, True)])
def test_the_best_rerank_score_decides_even_when_the_vector_looks_close(best, answerable) -> None:
    result, fused = reranked(best)  # vector similarity 0.9 everywhere must not rescue a low rerank
    verdict = judge(result, GATE)
    assert (verdict.answerable, verdict.basis, verdict.best, verdict.threshold) == (answerable, "rerank", best, 0.1)
    assert verdict.reason == (None if answerable else "low_relevance")


@pytest.mark.parametrize(("similarities", "answerable", "best"), [
    ([0.3, None, 0.59], False, 0.59), ([0.3, 0.6, None], True, 0.6), ([None, 0.71], True, 0.71),
])
def test_without_the_reranker_the_best_vector_similarity_decides(similarities, answerable, best) -> None:
    fused = [with_similarity(i, s) for i, s in enumerate(similarities)]
    skipped = RerankResult(candidates=fused, skipped=True, flags=["rerank_skipped"])
    verdict = judge(skipped, GATE)
    assert (verdict.answerable, verdict.basis, verdict.best) == (answerable, "vector", best)


def test_a_nan_similarity_neither_wins_nor_hides_a_real_one() -> None:
    """pgvector gives NaN for a zero-norm vector; max() with NaN first would return NaN."""
    nan = float("nan")
    skipped = RerankResult(candidates=[with_similarity(0, nan), with_similarity(1, 0.9)], skipped=True)
    verdict = judge(skipped, GATE)
    assert verdict.answerable and verdict.best == 0.9
    only_nan = judge(RerankResult(candidates=[with_similarity(0, nan)], skipped=True), GATE)
    assert not only_nan.answerable and only_nan.reason == "search_only"


def test_a_close_chunk_outside_the_context_does_not_open_the_gate() -> None:
    """The LLM sees only the top_k: candidate 8 (0.8) is not among them."""
    fused = [with_similarity(i, 0.2) for i in range(8)] + [with_similarity(8, 0.8)]
    skipped = RerankResult(candidates=fused[:4], skipped=True)
    verdict = judge(skipped, GATE)
    assert not verdict.answerable and verdict.best == 0.2
    scored = RerankResult(candidates=fused[:2], scores={c.chunk_id: 0.05 for c in fused[:2]} | {fused[8].chunk_id: 0.9})
    assert judge(scored, GATE).best == 0.05  # a score for a chunk outside the context does not count


def test_scores_only_for_chunks_outside_the_context_fall_back_to_similarity() -> None:
    chosen = [with_similarity(0, 0.75)]
    partial = RerankResult(candidates=chosen, scores={uuid_of(99): 0.9})
    verdict = judge(partial, GATE)
    assert verdict.basis == "vector" and verdict.answerable and verdict.best == 0.75


def uuid_of(i: int):
    import uuid

    return uuid.UUID(int=10_000 + i)


def test_every_reason_the_gate_gives_can_be_stored() -> None:
    from app.models.chat import REFUSAL_REASONS
    from app.services.rag.answerability import REASONS

    assert set(REASONS) <= set(REFUSAL_REASONS)


def test_no_score_at_all_is_search_only_and_no_candidate_is_refused() -> None:
    """Exhausting the embedding budget with no reranker must not switch the gate off."""
    fused = [with_similarity(i, None) for i in range(3)]
    verdict = judge(RerankResult(candidates=fused, skipped=True), GATE)
    assert not verdict.answerable and verdict.basis == "none"
    assert verdict.reason == "search_only" and verdict.flags == ("answerability_unknown",)
    empty = judge(RerankResult(candidates=[]), GATE)
    assert not empty.answerable and empty.reason == "low_relevance"


def test_thresholds_come_from_the_config_and_a_bot_may_only_make_them_stricter() -> None:
    settings = Settings(_env_file=None, answerable_rerank_threshold=0.25, answerable_vector_threshold=0.7)
    assert gate_settings(settings) == GateSettings(0.25, 0.7)
    assert gate_settings(settings, {"answerable_rerank_threshold": 0.4, "answerable_vector_threshold": 1}) == GateSettings(0.4, 1.0)
    assert gate_settings(settings, {"answerable_rerank_threshold": 0.25}).rerank_threshold == 0.25
    for looser in (0, 0.0, 0.24):  # a bot cannot loosen the gate (EVL-020)
        assert gate_settings(settings, {"answerable_rerank_threshold": looser, "answerable_vector_threshold": looser}) == GateSettings(0.25, 0.7)
    for bad in (1.5, -0.1, True, "0.3", None, float("nan")):
        assert gate_settings(settings, {"answerable_rerank_threshold": bad}).rerank_threshold == 0.25
    for bad in ({"answerable_rerank_threshold": 1.01}, {"answerable_vector_threshold": -0.01}):
        with pytest.raises(ValueError):
            Settings(_env_file=None, **bad)


async def test_with_fake_providers_a_question_found_in_a_long_passage_passes_the_gate() -> None:
    from app.providers.fakes import FakeReranker
    from app.services.rag.query import prepare_query
    from app.services.rag.rerank import rerank

    filler = " ".join(f"madde{i} kural{i * 7} hüküm{i * 13}" for i in range(100))  # ~300 distinct words
    long = candidate(0, filler + " Bütünleme sınavına dönem sonu sınavında başarısız olan öğrenciler girebilir.")
    unrelated = candidate(1, "Yemekhane menüsü haftalık olarak yayımlanır.")
    result = await rerank(FakeReranker(), prepare_query("Bütünleme sınavına kimler girebilir?"), [long, unrelated], top_k=4, timeout_ms=400)
    verdict = judge(result, GATE)
    assert verdict.answerable and verdict.basis == "rerank" and result.candidates[0].chunk_id == long.chunk_id
    # A long unrelated passage shares common words ("kadar", trigrams) and must still be refused.
    regulation = candidate(2, filler + " Başvurular dönem sonuna kadar öğrenci işlerine yapılır; belgeler elden teslim edilir.")
    for question in ("Kampüste otopark ücreti ne kadar?", "Otopark ne kadar?"):
        for passage in (unrelated, regulation):
            off_topic = await rerank(FakeReranker(), prepare_query(question), [passage], top_k=4, timeout_ms=400)
            assert not judge(off_topic, GATE).answerable, (question, passage.chunk_id)


def test_the_refusal_names_the_contact_and_two_distinct_closest_documents() -> None:
    a1 = with_similarity(0, 0.5, document_public_id="doc_a", document_title="Lisans Yönetmeliği", external_url="https://x.edu.tr/y")
    a2 = with_similarity(1, 0.5, document_public_id="doc_a", document_title="Lisans Yönetmeliği", external_url="https://x.edu.tr/y")
    untitled = with_similarity(2, 0.5, document_public_id="doc_u", document_title="  ")
    b = with_similarity(3, 0.5, document_public_id="doc_b", document_title="Staj Yönergesi", external_url=None)
    c = with_similarity(4, 0.5, document_public_id="doc_c", document_title="Yurt Duyurusu")
    answer = refusal([a1, a2, untitled, b, c], "  ogrenci@example.edu.tr · 0212 000 00 00 ", "tr")
    assert answer.message == answer_text("refusal_low_relevance", "tr")
    assert (answer.contact_heading, answer.contact_info) == (answer_text("refusal_contact", "tr"), "ogrenci@example.edu.tr · 0212 000 00 00")
    assert [(s.title, s.document_public_id, s.url) for s in answer.suggestions] == [
        ("Lisans Yönetmeliği", "doc_a", "https://x.edu.tr/y"), ("Staj Yönergesi", "doc_b", None)
    ]
    assert answer.suggestions_heading == answer_text("refusal_suggestions", "tr")


def test_search_only_mode_shows_the_best_three_chunks_with_excerpts() -> None:
    chunks = [
        with_similarity(i, None, document_public_id=f"doc_{i // 2}", document_title=f"Belge {i // 2}",
                        text=("Uzun bir madde metni " * 30) if i == 0 else f"Kısa metin {i}.")
        for i in range(5)
    ]
    answer = refusal(chunks, "bilgi@example.edu.tr", "en", reason="search_only")
    assert answer.message == answer_text("search_only", "en") and answer.suggestions_heading is None
    assert answer.contact_info == "bilgi@example.edu.tr"
    assert [(s.document_public_id, s.excerpt) for s in answer.suggestions][1:] == [("doc_0", "Kısa metin 1."), ("doc_1", "Kısa metin 2.")]
    first = answer.suggestions[0].excerpt
    assert first.endswith("…") and len(first) <= 241 and first.startswith("Uzun bir madde metni")
    assert all(s.excerpt is None for s in refusal(chunks, "", "en").suggestions)  # low_relevance: titles only


@pytest.mark.parametrize(("url", "kept"), [
    ("https://x.edu.tr/a?b=1", True), ("http://x.edu.tr", True), ("HTTPS://X.EDU.TR/y", True),
    ("javascript:alert(1)", False), ("JavaScript:alert(1)", False), ("data:text/html,<b>x</b>", False),
    ("//x.edu.tr/a", False), ("https://", False), ("ftp://x.edu.tr/f", False), ("http://[::1", False), (None, False), ("", False),
    ("  https://x.edu.tr/a  ", True), ("https://x.edu.tr/a\nb", False), ("ht\ttps://x.edu.tr", False),
    ("https://x.edu.tr/a b", False), ("https://ogrenci.x.edu.tr@phish.example/login", False),
    ("https://user:pw@x.edu.tr/", False), ("https://уни.edu.tr/", False), ("https://xn--80a1acn.edu.tr/", True),
    ("https://phish.example\\ogrenci.uni.edu.tr/login", False), ("https://x.edu.tr/a\\b", False), ("https://x%2eedu.tr/", False),
    ("https://x.edu.tr/a%20b", True), ("http://127.0.0.1/", False), ("http://10.0.0.5/admin", False),
    ("http://[::1]/", False), ("http://127.1/", False), ("http://intranet/", False), ("http://localhost:8000/", False),
    ("http://a.localhost/", False), ("http://0x7f.0.0.1/", False), ("http://2130706433/", False),
    ("http://x.0x10/", False), ("http://localhost.:8000/admin", False), ("http://intranet./", False),
    ("http://a.localhost./", False), ("http://.", False), ("https://www.yildiz.edu.tr./", True), ("http://127.0.0.1./", False), ("https://www.yildiz.edu.tr/", True), ("https://x.edu.tr/\u202efdp.exe", False), ("https://x.edu.tr/\u200bkayit", False),
    ("https://x.edu.tr/\ufeff", False), ("https://x.edu.tr/\u2066a", False), ("https://x.edu.tr/öğrenci", True), ("https://x.edu.tr/\x85a", False), ("https://x.edu.tr/\u1680a", False), ("https://x\u3000.edu.tr", False), ("\x00https://x.edu.tr", False),
])
def test_only_http_links_reach_a_suggestion(url, kept) -> None:
    doc = with_similarity(0, 0.5, document_public_id="doc_a", document_title="A", external_url=url)
    assert refusal([doc], "", "tr").suggestions[0].url == (url.strip() if kept else None)


def test_without_contact_info_or_documents_only_the_refusal_text_remains() -> None:
    answer = refusal([], "   ", "en")
    assert answer.message == answer_text("refusal_low_relevance", "en")
    assert answer.contact_heading is answer.contact_info is answer.suggestions_heading is None and answer.suggestions == []


def test_every_answer_text_has_turkish_and_english() -> None:
    from app.i18n.messages import ANSWER_TEXTS

    assert all(set(texts) == {"tr", "en"} and all(t.strip() for t in texts.values()) for texts in ANSWER_TEXTS.values())
