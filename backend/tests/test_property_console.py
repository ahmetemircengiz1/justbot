"""Property tests of the test console's response shaping (#109, RAG-001): whatever the
orchestrator's citation dicts and trace hold, the response is well typed and never raises."""

# covers: RAG-001

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from app.schemas.console import console_out
from app.services.chat.console import ConsoleAnswer, Passage, _number
from app.services.rag.orchestrator import Trace

json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=20),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=6), inner, max_size=3),
    max_leaves=8,
)
KEYS = ["id", "title", "article_no", "page", "date", "url", "snippet", "other"]
# A cached row's citations are JSON: an entry may be anything, not only an object (#109 review round 3).
citations = st.lists(st.dictionaries(st.sampled_from(KEYS), json_values, max_size=len(KEYS)) | json_values, max_size=6)
numbers = st.none() | st.floats(allow_nan=False, allow_infinity=False, width=32)
passages = st.lists(
    st.builds(
        Passage,
        document_id=st.none() | st.just("doc_" + "D" * 22),
        document_title=st.none() | st.text(max_size=20),
        ordinal=st.none() | st.integers(min_value=0, max_value=10_000),
        score=numbers,
        similarity=numbers,
        rerank_score=numbers,
    ),
    max_size=5,
)
traces = st.builds(
    Trace,
    pipeline_j=st.sampled_from(["j1", "j2", "j3", "j5"]),
    timings_ms=st.dictionaries(st.text(max_size=12), st.integers(min_value=0, max_value=60_000), max_size=6),
    flags=st.lists(st.text(max_size=20), max_size=5),
    over_budget=st.lists(st.text(max_size=12), max_size=3),
    tokens_in=st.integers(min_value=0, max_value=10**6),
    tokens_out=st.integers(min_value=0, max_value=10**6),
)


@given(cites=citations, trace=traces, found=passages, text=st.text(max_size=200))
@example(cites=[None, "x", {"title": "Yönetmelik"}], trace=Trace(), found=[], text="")
def test_the_response_is_well_typed_whatever_the_citations_and_trace_hold(cites, trace, found, text) -> None:
    out = console_out(
        ConsoleAnswer(
            text=text, refused=False, reason=None, refusal=None, citations=cites, pii_masked=False, language="tr",
            trace=trace, passages=found,
        )
    )
    objects = [c for c in cites if isinstance(c, dict)]
    assert [c.n for c in out.citations] == list(range(1, len(objects) + 1))
    for c in out.citations:
        for value in (c.id, c.title, c.article_no, c.date, c.url, c.snippet):
            assert value is None or isinstance(value, str)
        assert c.page is None or (isinstance(c.page, int) and not isinstance(c.page, bool))
    assert out.trace.timings_ms == trace.timings_ms and len(out.trace.passages) == len(found)
    assert out.answer == text
    out.model_dump_json()  # serialisable as the endpoint sends it


@given(value=json_values)
def test_a_score_is_a_float_or_nothing(value) -> None:
    got = _number(value)
    assert got is None or isinstance(got, float)
    if isinstance(value, bool) or not isinstance(value, int | float):
        assert got is None
