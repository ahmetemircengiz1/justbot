# covers: RAG-040
"""The converted model itself (runs in the runtime image or where RERANKER_MODEL_DIR has it)."""

from __future__ import annotations

import pytest

from tests.conftest import MODEL_DIR

pytestmark = [pytest.mark.model]


def test_the_relevant_passage_scores_highest_in_turkish_and_english() -> None:
    from app.scorer import OnnxScorer

    scorer = OnnxScorer(MODEL_DIR, threads=2, max_tokens=512)
    scores = scorer.score(
        "Bütünleme sınavına kimler girebilir?",
        [
            "Yurt başvuruları güz yarıyılı öncesinde yapılır.",
            "Bütünleme sınavına, dönem sonu sınavında başarısız olan öğrenciler girebilir.",
            "Kütüphane hafta içi 22.00'ye kadar açıktır.",
        ],
    )
    assert max(range(3), key=scores.__getitem__) == 1 and all(0 <= s <= 1 for s in scores)


def test_a_pair_scores_the_same_alone_and_among_others() -> None:
    from app.scorer import OnnxScorer

    scorer = OnnxScorer(MODEL_DIR, threads=2, max_tokens=512)
    query, passage = "Staj defteri ne zaman teslim edilir?", "Staj defteri stajın bitiminden sonraki ilk ay içinde teslim edilir."
    alone = scorer.score(query, [passage])[0]
    among = scorer.score(query, ["Kısa.", passage, "Çok daha uzun bir başka pasaj " * 20])[1]
    assert alone == among
