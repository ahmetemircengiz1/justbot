# covers: RAG-080, RAG-082
"""Properties: a classifier file never raises anything but its own error, and a prediction is a
known class with a real probability."""

from __future__ import annotations

import json

from hypothesis import HealthCheck, given, settings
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


@settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    st.lists(st.floats(min_value=0.51, max_value=0.99), min_size=1, max_size=3, unique=True),
    st.floats(min_value=0, max_value=1) | st.just(float("nan")),
)
def test_a_banded_class_always_gets_one_of_its_bands(tmp_path_factory, bounds, confidence) -> None:
    # covers: EVL-070, RAG-082
    from app.services.rag.classify import load_policy

    bounds = sorted(bounds)
    pipelines = ["j1", "j3", "j5", "j2"][: len(bounds) + 1]
    rows = [{"below": b, "pipeline": p} for b, p in zip(bounds, pipelines)] + [{"pipeline": pipelines[-1]}]
    table = {"i1": "j1", "i2": "j2", "i3": pipelines[-1], "i4": "j3", "i5": "j5", "i6": "j5"}
    directory = tmp_path_factory.mktemp("bands")
    (directory / "routing_policy.p.json").write_text(json.dumps({"version": "p", "table": table, "bands": {"i3": rows}}))
    chosen = load_policy("p", directory).choose("i3", confidence)
    if not confidence >= 0.5:
        assert chosen == "j2"
    else:
        expected = next((p for b, p in zip(bounds, pipelines) if confidence < b), pipelines[-1])
        assert chosen == expected
