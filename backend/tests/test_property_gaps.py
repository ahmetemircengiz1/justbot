# covers: RAG-141, SEC-030
"""Property tests of the knowledge-gap text helpers (#114): what the panel shows of a gap's
questions is masked whole before it is cut, never longer than its limit, and listed once."""

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from app.services.chat.gaps import QUESTION_CHARS, QUESTIONS_PER_GAP, _distinct, _masked
from app.services.privacy import pii

STUDENT_FORMAT = pii.compile_student_format("20######")
NUMBERISH = st.text(alphabet="0123456789 ", min_size=0, max_size=12)
QUESTION = st.builds(lambda a, b, c: a + b + c, st.text(max_size=400), NUMBERISH, st.text(max_size=400))


@given(QUESTION, st.sampled_from([None, 5, 40, QUESTION_CHARS]))
@example("Öğrenci no 20211234 transkript", 14)
@example("a" * 299 + " 20211234", QUESTION_CHARS)
def test_a_shown_question_is_masked_whole_then_cut(question, limit) -> None:
    shown = _masked(question, STUDENT_FORMAT, limit)
    whole = pii.mask(question, student_format=STUDENT_FORMAT).text
    if limit is None or len(whole) <= limit:
        assert shown == whole
    else:
        assert shown == whole[:limit] + "…"
        assert len(shown) == limit + 1
    # Masking is idempotent, so a question shown twice is shown the same.
    assert _masked(whole, STUDENT_FORMAT, limit) == shown


@given(st.lists(st.text(max_size=30), max_size=20))
@example(["Yaz okulu?", "yaz okulu?", "YAZ OKULU?", "Kayıt?"])
def test_questions_are_listed_once_in_order_and_at_most_three(questions) -> None:
    kept = _distinct(questions)
    assert len(kept) <= QUESTIONS_PER_GAP
    assert len({q.casefold() for q in kept}) == len(kept)
    # The first occurrences, in order.
    firsts: list[str] = []
    for q in questions:
        if q.casefold() not in {f.casefold() for f in firsts}:
            firsts.append(q)
    assert kept == firsts[:QUESTIONS_PER_GAP]
    assert _distinct(kept) == kept
