"""Property tests of the pipeline adapter's input handling (CON-031)."""

# covers: EVL-040

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from eval import pipeline
from eval.pipeline import _sentences, planted
from eval.run import RunError

_VALUES = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=True), st.text(max_size=40))


@given(st.dictionaries(st.text(max_size=20), _VALUES, max_size=6))
def test_any_parameters_are_a_lazy_system_or_a_run_error(parameters: dict[str, object]) -> None:
    try:
        lazy = pipeline.build(parameters)
    except RunError:
        return
    assert lazy.describe()["system"] == "pipeline"


@given(st.text(max_size=300), st.integers(min_value=0, max_value=5))
def test_any_answer_splits_into_sentences_citing_only_known_sources(text: str, sources: int) -> None:
    for sentence in _sentences(text, sources):
        assert all(1 <= n <= sources for n in sentence.citations)
        assert len(set(sentence.citations)) == len(sentence.citations)


@given(st.text(max_size=300))
def test_any_document_is_planted_or_left_out(document: str) -> None:
    candidate = planted(document)
    assert candidate is None or (candidate.text and candidate.similarity == 1.0)
