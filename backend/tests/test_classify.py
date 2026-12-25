# covers: RAG-080, RAG-081, RAG-082, RAG-083, ING-052
"""The question classifier, the policy file, and what the pipeline does with them."""

from __future__ import annotations

import json

import pytest

from app.providers.fakes import FakeLLM, FakeResponse
from app.services.rag.classify import (
    QuestionClassifier,
    RoutingFileError,
    load_classifier,
    load_policy,
    parse_classifier,
)
from app.services.rag.grounding import Completed
from app.services.rag.orchestrator import Ask, Refused
from app.services.rag.resilience import RoutingPolicy
from tests.test_orchestrator import GOOD, FakeSearcher, ScoreReranker, orchestrator, run

TABLE = {"i1": "j1", "i2": "j2", "i3": "j2", "i4": "j3", "i5": "j5", "i6": "j5"}


def sure_of(name: str, *, strength: float = 10.0) -> QuestionClassifier:
    """Names `name` whatever the question (the weights are zero, the bias decides)."""
    classes = (name, "i2" if name != "i2" else "i1")
    return QuestionClassifier("clf-t", "m@768", classes, ((0.0,) * 768,) * 2, (strength, 0.0))


def write(tmp_path, kind: str, name: str, data: object):
    (tmp_path / f"{kind}.{name}.json").write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return tmp_path


# --- the files -----------------------------------------------------------------------------------


def test_the_shipped_policy_is_the_spec_table() -> None:
    policy = load_policy("default-v1")
    assert policy.version == "default-v1" and dict(policy.table) == TABLE == dict(RoutingPolicy().table)


@pytest.mark.parametrize("data", [
    "{", "[]", {"version": "other", "table": TABLE}, {"version": "p", "table": {"i1": "j1"}},
    {"version": "p", "table": {**TABLE, "i1": "j9"}}, {"version": "p", "table": {**TABLE, "i1": ["j1"]}},
    {"version": "p", "table": {**TABLE, "i1": "j0"}}, {"version": "p", "table": {**TABLE, "i6": "j2"}},
])
def test_a_broken_policy_file_is_refused(tmp_path, data) -> None:
    with pytest.raises(RoutingFileError):
        load_policy("p", write(tmp_path, "routing_policy", "p", data))


SPLIT = {"version": "p", "table": {**TABLE, "i3": "j2"}, "bands": {"i3": [{"below": 0.62, "pipeline": "j3"}, {"pipeline": "j2"}]}}


def test_a_split_class_follows_the_confidence_bands(tmp_path) -> None:
    # covers: EVL-070
    policy = load_policy("p", write(tmp_path, "routing_policy", "p", SPLIT))
    assert policy.choose("i3", 0.55) == "j3" and policy.choose("i3", 0.62) == "j2" and policy.choose("i3", 0.99) == "j2"
    assert policy.choose("i3", 0.4) == "j2"  # unsure: the safe pipeline first (RAG-082)
    assert policy.choose("i1", 0.9) == "j1" and policy.choose("i6", None) == "j5"


@pytest.mark.parametrize("bands", [
    [], {"i3": []}, {"i3": [{"pipeline": "j2"}]}, {"i6": [{"below": 0.7, "pipeline": "j2"}, {"pipeline": "j5"}]},
    {"i3": [{"below": 0.62, "pipeline": "j3"}, {"pipeline": "j1"}]},  # the table says j2
    {"i3": [{"below": 0.4, "pipeline": "j3"}, {"pipeline": "j2"}]},  # below the confidence floor
    {"i3": [{"below": 1.01, "pipeline": "j3"}, {"pipeline": "j2"}]},
    {"i3": [{"below": 0.8, "pipeline": "j3"}, {"below": 0.7, "pipeline": "j1"}, {"pipeline": "j2"}]},  # falling
    {"i3": [{"below": True, "pipeline": "j3"}, {"pipeline": "j2"}]},
    {"i3": [{"below": "0.7", "pipeline": "j3"}, {"pipeline": "j2"}]},
    {"i3": [{"below": 0.7, "pipeline": "j4"}, {"pipeline": "j2"}]},
    {"i3": [{"below": 0.7, "pipeline": "j3"}, {"below": 0.9, "pipeline": "j2"}]},  # no open band
    {"i3": [{"below": 0.7, "pipeline": "j3", "x": 1}, {"pipeline": "j2"}]},
])
def test_a_broken_band_is_refused(tmp_path, bands) -> None:
    with pytest.raises(RoutingFileError):
        load_policy("p", write(tmp_path, "routing_policy", "p", {**SPLIT, "bands": bands}))


@pytest.mark.parametrize("name", ["../x", "a/b", "A", "x.json", ""])
def test_a_file_is_named_never_located(tmp_path, name) -> None:
    with pytest.raises(RoutingFileError):
        load_policy(name, tmp_path)


def test_a_classifier_is_used_only_with_its_own_embedding_model(tmp_path) -> None:
    data = {**sure_of("i1").to_json(), "version": "clf-t"}
    write(tmp_path, "question_classifier", "clf-t", data)
    assert load_classifier("clf-t", "m@768", tmp_path) == sure_of("i1")
    assert load_classifier("clf-t", "other@768", tmp_path) is None
    assert load_classifier("clf-t", None, tmp_path) is None
    assert load_classifier("clf-u", "m@768", tmp_path) is None  # not there
    assert load_classifier("", "m@768", tmp_path) is None


@pytest.mark.parametrize("change", [
    {"classes": ["i1", "i6"]}, {"classes": ["i1", "i1"]}, {"classes": ["i1"]}, {"bias": [1.0]}, {"bias": "12"},
    {"weights": [[0.0], [0.0, 1.0]]}, {"weights": [[], []]}, {"weights": [[True], [False]]}, {"weights": [[10**400], [0]]},
    {"model": ""}, {"model": None}, {"version": "../x"},
])
def test_a_broken_classifier_is_refused(change) -> None:
    good = {"version": "c", "model": "m", "classes": ["i1", "i2"], "weights": [[0.0], [1.0]], "bias": [0, 1]}
    assert parse_classifier(good).classes == ("i1", "i2")
    with pytest.raises(RoutingFileError):
        parse_classifier({**good, **change})


# --- in the pipeline -----------------------------------------------------------------------------


async def test_the_class_chooses_the_pipeline_and_is_traced() -> None:
    reranker, searcher = ScoreReranker(), FakeSearcher()
    events, trace = await run(orchestrator(searcher=searcher, reranker=reranker, classifier=sure_of("i1")))
    assert isinstance(events[-1], Completed) and reranker.calls == 0
    assert (trace.pipeline_j, trace.query_class_i) == ("j1", "i1") and trace.router_confidence > 0.99
    assert "classify" in trace.timings_ms and searcher.embedded == 1  # the search's own vector


async def test_an_unsure_class_takes_the_safe_pipeline_and_is_still_traced() -> None:
    _, trace = await run(orchestrator(classifier=sure_of("i5", strength=-0.1)))
    assert trace.pipeline_j == "j2" and trace.query_class_i == "i2"
    unsure = QuestionClassifier("c", "m", ("i5", "i1", "i4"), ((0.0,) * 768,) * 3, (0.1, 0.0, 0.0))
    _, trace = await run(orchestrator(classifier=unsure))
    assert trace.pipeline_j == "j2" and trace.query_class_i == "i5" and trace.router_confidence < 0.5


async def test_an_out_of_scope_question_is_refused_without_search_or_llm() -> None:
    searcher, llm = FakeSearcher(), FakeLLM([FakeResponse(GOOD)])
    events, trace = await run(orchestrator(llm, searcher, classifier=sure_of("i5")))
    assert isinstance(events[-1], Refused) and events[-1].reason == "out_of_scope"
    assert not searcher.searched and not llm.calls and trace.question_vector is not None


async def test_a_class_never_loosens_the_input_guard() -> None:
    _, trace = await run(
        orchestrator(classifier=sure_of("i1")), Ask("Harç ücreti ne kadar?", guard_level="medium")
    )
    assert trace.pipeline_j == "j2" and trace.query_class_i == "i1"
    events, trace = await run(orchestrator(classifier=sure_of("i1")), Ask("Harç ücreti ne kadar?", guard_level="high"))
    assert isinstance(events[-1], Refused) and events[-1].reason == "input_guard" and trace.query_class_i == "i6"


@pytest.mark.parametrize("vector", [None, (0.1,) * 5, (float("nan"),) * 768])
async def test_without_a_readable_vector_there_is_no_class(vector) -> None:
    _, trace = await run(orchestrator(searcher=FakeSearcher(vector=vector), classifier=sure_of("i5")))
    assert trace.pipeline_j == "j2" and trace.query_class_i is None and trace.router_confidence is None


async def test_a_class_the_caller_names_is_kept() -> None:
    _, trace = await run(orchestrator(classifier=sure_of("i5")), Ask("Harç ücreti ne kadar?", query_class="i1", confidence=0.9))
    assert trace.pipeline_j == "j1" and trace.query_class_i == "i1"


def test_no_classifier_is_set_until_one_is_trained() -> None:
    from tests.test_orchestrator import SETTINGS

    assert SETTINGS.question_classifier == "" and SETTINGS.routing_policy == "default-v1"
