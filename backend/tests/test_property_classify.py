# covers: RAG-080, RAG-082
"""Properties: a classifier file never raises anything but its own error, and a prediction is a
known class with a real probability."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from app.services.rag.classify import LEARNED_CLASSES, QuestionClassifier, RoutingFileError, parse_classifier
from app.services.rag.resilience import RoutingPolicy

json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=5), inner, max_size=3),
    max_leaves=8,
)
numbers = st.floats(min_value=-1e3, max_value=1e3)


@st.composite
def classifiers(draw):
    classes = tuple(draw(st.lists(st.sampled_from(LEARNED_CLASSES), min_size=2, max_size=5, unique=True)))
    size = draw(st.integers(1, 6))
    row = st.lists(numbers, min_size=size, max_size=size).map(tuple)
    weights = tuple(draw(row) for _ in classes)
    return QuestionClassifier("c", "m", classes, weights, tuple(draw(numbers) for _ in classes))


@given(st.dictionaries(st.sampled_from(["version", "model", "classes", "weights", "bias"]), json_values))
def test_any_file_content_is_read_or_refused(data) -> None:
    try:
        parse_classifier(data)
    except RoutingFileError:
        pass


@given(classifiers())
def test_a_classifier_survives_its_file(classifier) -> None:
    assert parse_classifier(classifier.to_json()) == classifier


@given(classifiers(), st.lists(st.floats(), max_size=8))
def test_a_prediction_is_a_known_class_with_a_probability(classifier, vector) -> None:
    found = classifier.predict(vector)
    if len(vector) != len(classifier.weights[0]):
        assert found is None
    if found is not None:
        assert found.query_class in classifier.classes
        assert 1 / len(classifier.classes) - 1e-9 <= found.confidence <= 1 + 1e-9
        pipeline = RoutingPolicy().choose(found.query_class, found.confidence)
        assert pipeline in {"j1", "j2", "j3", "j5"} and (found.confidence >= 0.5 or pipeline == "j2")
