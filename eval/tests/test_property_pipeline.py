"""Property tests of the pipeline adapter's input handling (CON-031)."""

# covers: EVL-040

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from eval import pipeline
from eval.pipeline import planted
from eval.run import RunError
from app.providers.fakes import FakeLLM, FakeResponse
from eval.tests.test_pipeline import item, run, system

_VALUES = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(allow_nan=True), st.text(max_size=40))


@given(st.dictionaries(st.text(max_size=20), _VALUES, max_size=6))
def test_any_parameters_are_a_lazy_system_or_a_run_error(parameters: dict[str, object]) -> None:
    try:
        lazy = pipeline.build(parameters)
    except RunError:
        return
    assert lazy.describe()["system"] == "pipeline"


@settings(max_examples=60)
@given(st.text(max_size=200))
def test_any_answer_records_sentences_citing_only_prompt_sources(text: str) -> None:
    result = run(system(FakeLLM([FakeResponse(text)])).answer(item()))
    for sentence in result.sentences:
        assert all(1 <= n <= len(result.cited) for n in sentence.citations)
        assert len(set(sentence.citations)) == len(sentence.citations)
    assert not result.refused or result.sentences == []


@given(st.text(max_size=300))
def test_any_document_is_planted_or_left_out(document: str) -> None:
    for candidate in planted(document):
        assert candidate.text and candidate.similarity == 1.0
        assert "\x00" not in candidate.text
