# covers: RAG-094, RAG-100, RAG-101, RAG-102
"""Properties: the verifier never raises, ends with exactly one outcome, and never shows an unchecked sentence."""

from __future__ import annotations

import dataclasses

from hypothesis import example, given
from hypothesis import strategies as st

from app.services.rag.grounding import (
    AnswerVerifier,
    Completed,
    Delta,
    Replace,
    extract_facts,
    split_sentences,
)
from app.services.rag.prompt import GenerationSettings, build_answer_prompt
from tests.test_rerank import candidate

PIECES = [
    "Staj", " ", "20", "1.500", "%20", "10.08.2026", "10 Ağustos", "14:30", "[S1]", "[S2]", "[S9]", "[S1, S2]",
    ".", "!", "?", "…", "\n", "- ", "3. ", "Prof. ", "<<NO_ANSWER>>", "&lt;", "&#xab;", "**", "\"", "[", "]", "2026-08-10",
]
texts = st.lists(st.sampled_from(PIECES) | st.text(max_size=5), max_size=40).map("".join)
source_texts = st.lists(st.sampled_from(PIECES[:9]) | st.text(max_size=8), max_size=20).map("".join)
finishes = st.sampled_from(["stop", "max_tokens", "blocked", "other"])


def make_prompt(first: str, second: str):
    sources = [dataclasses.replace(candidate(0, first or "x"), document_title="A"),
               dataclasses.replace(candidate(1, second or "y"), document_title="B", document_public_id="doc_b")]
    return build_answer_prompt(
        institution="K", bot_name="B", question_masked="q", candidates=sources, lang="tr", pipeline="j2",
        generation=GenerationSettings(),
    )


@given(texts, source_texts, source_texts, st.integers(1, 9), finishes)
@example("Staj 20 [S1]. Sonra 99 [S1].", "Staj 20", "", 3, "stop")
@example("<<NO_ANSWER>>", "", "", 1, "stop")
def test_the_verifier_never_raises_and_ends_with_one_outcome(text, first, second, size, finish) -> None:
    verifier = AnswerVerifier(make_prompt(first, second), "", "tr", "Europe/Istanbul")
    events = []
    for i in range(0, len(text), size):
        events += verifier.feed(text[i:i + size])
    events += verifier.finish(finish)
    outcomes = [e for e in events if isinstance(e, Replace | Completed)]
    assert len(outcomes) == 1 and events[-1] is outcomes[0]
    shown = "".join(e.text for e in events if isinstance(e, Delta))
    if isinstance(events[-1], Completed):
        assert events[-1].text == shown and events[-1].citations
        for delta in (e for e in events if isinstance(e, Delta)):
            assert verifier.check(delta.text).ok  # nothing unchecked was shown
    assert verifier.feed("more") == [] and verifier.finish("stop") == []


@given(texts, st.booleans())
def test_split_gives_back_the_buffer(buffer, final) -> None:
    sentences, rest = split_sentences(buffer, final=final)
    assert "".join(sentences) + rest == buffer
    assert not final or rest == ""


@given(st.text(max_size=200))
def test_fact_extraction_never_raises(text) -> None:
    facts = extract_facts(text)
    assert all(values for values in facts.numbers)
