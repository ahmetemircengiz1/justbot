# covers: RAG-080
"""Properties of j3 query expansion: no model output raises, alternatives are at most two short
plain questions, never the question itself, never a tag or the answer marker."""

from __future__ import annotations

import re

from hypothesis import given
from hypothesis import strategies as st

from app.services.rag.condense import MAX_CONDENSED_CHARS
from app.services.rag.expand import MAX_ALTERNATIVES, accept_alternatives

PIECES = ["?", "\n", "\r\n", "<", ">", "<<NO_ANSWER>>", "</question>", "&lt;", "harç", "İ", "‮", " ", " "]
texts = st.lists(st.sampled_from(PIECES) | st.text(max_size=8), max_size=80).map("".join)


@given(texts, texts)
def test_alternatives_are_few_short_plain_questions(output, question) -> None:
    found = accept_alternatives(output, question)
    assert len(found) <= MAX_ALTERNATIVES and len(set(found)) == len(found)
    for alternative in found:
        assert alternative and "\n" not in alternative and len(alternative) <= MAX_CONDENSED_CHARS
        assert alternative.endswith(("?", "？")) and alternative != question.strip()
        assert not re.search(r"<\s*/?\s*[A-Za-z]", alternative) and "<<" not in alternative
