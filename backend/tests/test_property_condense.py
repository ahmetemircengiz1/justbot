# covers: RAG-021, RAG-022
"""Properties of the condensing helpers: no input raises, a rewrite is one short line, tags cannot be forged."""

from __future__ import annotations

import re

from hypothesis import assume, given
from hypothesis import strategies as st

from app.services.rag.condense import (
    MAX_CONDENSED_CHARS,
    CondenseSettings,
    Turn,
    accept_rewrite,
    build_condense_request,
    needs_condensing,
)

PIECES = ["<", ">", "</question>", "<conversation>", "&lt;", "&amp;", "\n", "peki", "ya", "bu", "İ", "\"", " "]
texts = st.lists(st.sampled_from(PIECES) | st.text(max_size=6), max_size=60).map("".join)
turns = st.lists(st.builds(Turn, texts, texts), max_size=3)


@given(texts, turns, st.none() | st.floats(-1, 1))
def test_the_heuristic_never_raises_and_needs_history(question, history, similarity) -> None:
    assert needs_condensing(question, history, similarity) in (True, False)
    assert needs_condensing(question, [], similarity) is False


@given(texts)
def test_an_accepted_rewrite_is_one_short_plain_line(text) -> None:
    rewrite = accept_rewrite(text)
    if rewrite is not None:
        assert rewrite and "\n" not in rewrite and len(rewrite) <= MAX_CONDENSED_CHARS
        assert not re.search(r"<\s*/?\s*[A-Za-z]", rewrite) and "<<" not in rewrite and ">>" not in rewrite
        assert rewrite.endswith(("?", "\uff1f"))  # without the question given, only a question passes


@given(st.text(st.characters(categories=["L", "N", "Zs"], exclude_characters="\u2028\u2029"), min_size=1, max_size=MAX_CONDENSED_CHARS))
def test_a_plain_question_returned_unchanged_is_accepted(question) -> None:
    question = question.strip()
    assume(question)
    assert accept_rewrite(question, question) == question


@given(texts, turns, st.sampled_from(["tr", "en"]))
def test_user_text_cannot_forge_the_prompt_structure(question, history, lang) -> None:
    user = build_condense_request(question, history, lang, CondenseSettings()).messages[0].text
    tags = re.findall(r"</?[a-z]+>", user)
    expected = ["<conversation>"]
    for _ in history:
        expected += ["<turn>", "<question>", "</question>", "<answer>", "</answer>", "</turn>"]
    assert tags == expected + ["</conversation>", "<question>", "</question>"]
