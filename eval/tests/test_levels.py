"""A DOE run's factor levels and what each one sets in the pipeline (#168)."""

# covers: EVL-060, EVL-064

from __future__ import annotations

import pytest

from app.services.rag.retrieval import SearchSettings

from eval import doe, levels, pipeline
from eval.run import RunError

ALL = {"doe_run": 5, "doe_a": 1, "doe_b": 1, "doe_c": 1, "doe_d": 1, "doe_e": 1, "doe_f": 1}


def test_a_run_without_levels_is_the_product() -> None:
    assert levels.parse({"institution_id": "x"}) is None


def test_every_factor_sets_its_own_lever() -> None:
    plus = levels.parse(ALL)
    minus = levels.parse({k: (-1 if k != "doe_run" else 5) for k in ALL})
    assert (plus.chunking, minus.chunking) == ("structured", "fixed") and minus.twin and not plus.twin
    assert (plus.rerank, minus.rerank) == (True, False)
    assert (plus.top_k, minus.top_k) == (8, 4)
    assert (plus.prompt_version, minus.prompt_version) == (2, 1)
    assert (plus.text_arm, plus.folded_arm) == (True, True)
    assert (minus.text_arm, minus.folded_arm) == (False, False)


@pytest.mark.parametrize(("b", "e", "arms"), [
    (-1, -1, ("vector",)), (-1, 1, ("vector",)), (1, -1, ("vector", "text")), (1, 1, ("vector", "text", "folded")),
])
def test_search_arms_follow_b_and_e(b, e, arms) -> None:
    found = levels.parse({**ALL, "doe_b": b, "doe_e": e})
    search = found.search(SearchSettings(arm_limit=17))
    assert search.arm_limit == 17  # everything else stays as configured
    assert (search.text_arm, search.folded_arm) == ("text" in arms, "folded" in arms)
    assert tuple(found.described()["search_arms"]) == arms


def test_the_top_k_is_set_on_the_bot_and_nothing_else_changes() -> None:
    found = levels.parse({**ALL, "doe_d": -1})
    settings = {"contact_info": "x", "top_k": 10}
    assert found.bot_settings(settings) == {"contact_info": "x", "top_k": 4}
    assert settings["top_k"] == 10  # not changed in place


@pytest.mark.parametrize(("change", "message"), [
    ({"doe_a": None}, "doe_a is missing"),
    ({"doe_b": 0}, "doe_b is -1 or \\+1"),
    ({"doe_c": True}, "doe_c is -1 or \\+1"),
    ({"doe_d": "1"}, "doe_d is -1 or \\+1"),
    ({"doe_e": 1.0}, "doe_e is -1 or \\+1"),
    ({"doe_f": 2}, "doe_f is -1 or \\+1"),
    ({"doe_run": 0}, "doe_run"),
    ({"doe_run": True}, "doe_run"),
])
def test_a_broken_or_partial_run_is_refused(change, message) -> None:
    parameters = {**ALL, **change}
    parameters = {k: v for k, v in parameters.items() if v is not None}
    with pytest.raises(RunError, match=message):
        levels.parse(parameters)
    with pytest.raises(RunError, match=message):  # before anything is opened
        pipeline.build({"institution_id": "00000000-0000-0000-0000-00000000000a", **parameters})


def test_a_run_number_alone_is_no_run() -> None:
    with pytest.raises(RunError, match="doe_a is missing"):
        levels.parse({"doe_run": 3})


def test_every_configuration_the_design_writes_is_accepted(tmp_path) -> None:
    import yaml

    base = tmp_path / "base.yaml"
    base.write_text(yaml.safe_dump({"system": "eval.pipeline:build", "parameters": {"institution_id": "00000000-0000-0000-0000-00000000000a"}}))
    written = doe.write_design(doe.fraction(), tmp_path / "out", base)
    configs = [p for p in written if p.name.startswith("run-")]
    assert len(configs) == 16
    for k, path in enumerate(configs, 1):
        parameters = yaml.safe_load(path.read_text(encoding="utf-8"))["parameters"]
        lazy = pipeline.build(parameters)
        found = levels.parse(parameters)
        assert found.run == k and lazy.describe()["parameters"] == parameters


def test_the_description_says_what_each_level_meant() -> None:
    found = levels.parse({**ALL, "doe_a": -1, "doe_c": -1})
    assert found.described() == {
        "run": 5,
        "levels": {"doe_a": -1, "doe_b": 1, "doe_c": -1, "doe_d": 1, "doe_e": 1, "doe_f": 1},
        "chunking": "fixed",
        "search_arms": ["vector", "text", "folded"],
        "rerank": False,
        "top_k": 8,
        "answer_prompt": 2,
        "routing_policy": "doe-j2",
    }
