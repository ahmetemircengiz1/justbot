# covers: RAG-010, RAG-030, RAG-031, CON-031
"""Properties: any question either is refused with a documented code or yields folded words only;
the text search input built from them is always valid text search syntax for Postgres."""

from __future__ import annotations

import re

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from sqlalchemy import text

from app.errors import ProblemError
from app.services.rag.query import MAX_QUESTION_CHARS, MAX_TERMS, prepare_query
from app.services.rag.retrieval import rrf, websearch_text

WORD = re.compile(r"[^\W_]+")
questions = st.text(max_size=1200) | st.text(
    alphabet="abcçğıöşü -()|&!:*<>\'ORANDNOT\u200b\u0307", max_size=80
)


@given(questions)
@example('"" - OR or and NOT !! (( :* <->')
@example("\u0130\u0307stanbul \u200b")
def test_any_question_is_refused_cleanly_or_reduced_to_folded_words(question) -> None:
    try:
        prepared = prepare_query(question)
    except ProblemError as refused:
        assert refused.code in ("question_empty", "question_too_long")
        return
    assert 0 < len(prepared.text) <= MAX_QUESTION_CHARS
    assert len(prepared.terms) <= MAX_TERMS and len(set(prepared.terms)) == len(prepared.terms)
    assert all(WORD.fullmatch(t) and t != "or" for t in prepared.terms)
    assert len(prepared.words) <= MAX_TERMS
    assert all(WORD.fullmatch(w) and w.lower() != "or" for w in prepared.words)
    assert prepared.language in ("tr", "en")


@given(st.lists(st.integers(0, 30), max_size=40), st.lists(st.integers(0, 30), max_size=40))
def test_rrf_is_a_permutation_of_the_union_with_falling_scores(a, b) -> None:
    import uuid

    ids = lambda xs: [uuid.UUID(int=x) for x in xs]  # noqa: E731
    fused = rrf({"a": ids(a), "b": ids(b)})
    assert {f[0] for f in fused} == set(ids(a)) | set(ids(b))
    scores = [f[1] for f in fused]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.db
@settings(max_examples=40, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(questions, st.dictionaries(st.text(max_size=6), st.lists(st.text(max_size=8), max_size=2), max_size=3))
async def test_the_built_search_text_is_always_accepted_by_postgres(app_db, question, alternatives) -> None:
    try:
        prepared = prepare_query(question)
    except ProblemError:
        return
    # Alternatives come from the vocabulary (database text); here they are arbitrary.
    built = websearch_text(prepared.terms, alternatives)
    assert all(WORD.fullmatch(token) for token in built.split(" or ") if token)
    async with app_db.sessions() as s:
        for config in ("turkish", "simple"):
            await s.execute(text("SELECT websearch_to_tsquery(CAST(:c AS regconfig), :q)"), {"c": config, "q": built})
