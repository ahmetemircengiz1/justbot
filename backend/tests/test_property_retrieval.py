# covers: RAG-010, RAG-030, RAG-031, CON-031
"""Properties: any question either is refused with a documented code or yields folded words only;
the text search input built from them is always valid text search syntax for Postgres."""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from sqlalchemy import text

from app.errors import ProblemError
from app.services.rag.query import MAX_QUESTION_CHARS, WORD, prepare_query
from app.services.rag.retrieval import lexemes, rrf, tsquery_text

lexeme = st.text(st.characters(blacklist_characters="\x00", blacklist_categories=("Cs",)), min_size=1, max_size=8)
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
    assert len(set(prepared.terms)) == len(prepared.terms) and all(WORD.fullmatch(t) for t in prepared.terms)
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
@given(questions, st.lists(lexeme, min_size=1, max_size=4))
async def test_the_built_tsquery_holds_exactly_the_lexemes_given(app_db, question, extra) -> None:
    """Whatever the question and whatever the vocabulary holds (alternatives are database text,
    here arbitrary), the tsquery parses and matches exactly its own lexemes: no lexeme turns into
    an operator, a weight or a prefix."""
    try:
        prepared = prepare_query(question)
    except ProblemError:
        return
    async with app_db.sessions() as s:
        for config, source in (("turkish", prepared.text), ("simple", prepared.folded)):
            found = await lexemes(s, config, source)
            items = list(dict.fromkeys([*found, *extra]))
            built = tsquery_text(found, {found[0]: extra} if found else {"": extra}) if found else tsquery_text(extra)
            row = (
                await s.execute(
                    text(
                        "SELECT array_to_tsvector(CAST(:items AS text[])) @@ CAST(:q AS tsquery),"
                        " array_to_tsvector(ARRAY['zz-not-there']) @@ CAST(:q AS tsquery)"
                    ),
                    {"items": items, "q": built},
                )
            ).one()
            assert row[0] is True and (row[1] is False or "zz-not-there" in items)
