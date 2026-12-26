# covers: EVL-080, EVL-081
"""The load test's pieces (#170): the paced fake LLM and its marker, the settings that keep it
out of production, the seed, the EVL-081 pass rule, and a reduced smoke run through the real
app (sessions, chat stream, limits) with the load fakes."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
from hypothesis import given, settings as hsettings, strategies as st
from pydantic import ValidationError

from app.config import Environment
from app.providers import build_providers
from app.providers.llm import LLMMessage, LLMRequest, TextDelta
from app.providers.load import LoadHumanCheck, LoadLLM
from app.providers.load_pace import TTFT_MEDIAN_S, llm_seconds, marker, number_of, pace
from tests.test_panel_sessions import clock, panel_app  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parents[2]


def _passrule():
    spec = importlib.util.spec_from_file_location("passrule", ROOT / "loadtest" / "passrule.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["passrule"] = module
    spec.loader.exec_module(module)
    return module


passrule = _passrule()


# --- the paced fake LLM ------------------------------------------------------------------------


@given(st.integers(min_value=0, max_value=2**32 - 1))
def test_a_marker_round_trips_and_fixes_the_pace(n: int) -> None:
    assert number_of(f"Harç ne kadar? {marker(n)}") == n
    assert pace(n) == pace(n) and llm_seconds(n) == llm_seconds(n)
    assert 0 < pace(n)[0] <= 10


@given(st.text(max_size=200))
def test_any_text_reads_as_a_number_or_none(text: str) -> None:
    found = number_of(text)
    assert found is None or 0 <= found < 2**32


def test_the_first_token_median_is_about_600_ms() -> None:
    firsts = sorted(pace(n)[0] for n in range(2001))
    assert abs(firsts[1000] - TTFT_MEDIAN_S) < 0.06


async def test_the_load_llm_streams_at_the_marked_pace(monkeypatch) -> None:
    clock = [100.0]

    async def fake_sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: clock[0])
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    n = 12345
    earlier = f"önceki soru {marker(7)}"
    request = LLMRequest(system="s", messages=(LLMMessage(role="user", text=f"{earlier} soru {marker(n)}"),),
                         prompt_version="answer.v2")
    events = [e async for e in LoadLLM().stream(request)]
    deltas = [e for e in events if isinstance(e, TextDelta)]
    assert abs(clock[0] - 100.0 - llm_seconds(n)) < 1e-9 and len(deltas) == pace(n)[1]  # the last marker's pace
    assert "[S1]" in "".join(d.text for d in deltas)


@pytest.mark.parametrize("version", ["answer.v2+c1+u1", "answer_conflict.v1"])
async def test_every_answer_prompt_is_paced(monkeypatch, version: str) -> None:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    request = LLMRequest(system="s", messages=(LLMMessage(role="user", text=f"soru {marker(5)}"),), prompt_version=version)
    [e async for e in LoadLLM().stream(request)]
    assert slept and max(slept) > 0


async def test_helper_calls_answer_at_once_as_the_pipeline_accepts_them(monkeypatch) -> None:
    from app.services.rag.condense import accept_rewrite
    from app.services.rag.expand import accept_alternatives
    from app.services.rag.prompt import escape

    async def no_sleep(seconds: float) -> None:
        raise AssertionError("a helper call is not paced")

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    question = f"Lisans öğrencileri için harç ücreti ödeme takvimi nedir & ne zaman {marker(3)}"
    wrapped = f"<conversation>\n<turn><question>eski</question></turn>\n</conversation>\n<question>{escape(question)}</question>"

    async def reply(version: str) -> str:
        request = LLMRequest(system="s", messages=(LLMMessage(role="user", text=wrapped),), prompt_version=version)
        return "".join(e.text for e in [e async for e in LoadLLM().stream(request)] if isinstance(e, TextDelta))

    assert accept_rewrite(await reply("condense.v1"), question) == question
    assert len(accept_alternatives(await reply("expand.v1"), question)) == 2
    assert await reply("gate_questions.v1") == question


async def test_the_load_human_check_takes_only_its_tokens() -> None:
    check = LoadHumanCheck(hostname="chat.test")
    assert (await check.verify("load-pass-abc", action="x")).ok
    assert not (await check.verify("load-pass-", action="x")).ok
    assert not (await check.verify("fake-pass", action="x")).ok


# --- never in production -----------------------------------------------------------------------


def test_the_load_profile_needs_fake_mode(panel_app) -> None:
    settings = panel_app.state.settings
    with pytest.raises(ValidationError):
        type(settings).model_validate({**settings.model_dump(), "provider_mode": "real", "fake_profile": "load"})
    with pytest.raises(ValidationError):
        type(settings).model_validate(
            {**settings.model_dump(), "justbot_env": Environment.PROD, "provider_mode": "fake", "fake_profile": "load"}
        )
    loaded = settings.model_copy(update={"fake_profile": "load"})
    assert isinstance(build_providers(loaded).llm, LoadLLM)
    assert not isinstance(build_providers(settings).llm, LoadLLM)



def test_every_load_profile_value_is_a_valid_setting(panel_app) -> None:
    """loadtest/load.env is read only by a real run: a value past a setting's bounds would surface
    there, not here. Every key must name a setting and validate; the provider limits (#175) sit at
    their caps so the fake LLM's calls are never queued and read as platform latency."""
    settings = panel_app.state.settings
    pairs = {}
    for line in (ROOT / "loadtest" / "load.env").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            key, _, value = line.partition("=")
            pairs[key.strip().lower()] = value.strip()
    fields = type(settings).model_fields
    assert set(pairs) <= set(fields), sorted(set(pairs) - set(fields))
    loaded = type(settings).model_validate({**settings.model_dump(), **pairs})
    for name in ("llm_requests_per_minute", "llm_tokens_per_minute"):
        ceiling = next(m.le for m in fields[name].metadata if getattr(m, "le", None) is not None)
        assert getattr(loaded, name) == ceiling

# --- the pass rule ----------------------------------------------------------------------------


def answer(ok: bool = True, total: float = 1.0, llm: float | None = 0.9) -> dict:
    return {"kind": "answer", "ok": ok, "total_s": total, "llm_s": llm}


def test_the_pass_rule_passes_a_clean_run() -> None:
    verdict = passrule.evaluate([answer() for _ in range(1000)], [400.0] * 50)
    assert verdict.passed and verdict.error_rate == 0 and abs(verdict.overhead_p95_s - 0.1) < 1e-9


@pytest.mark.parametrize(
    ("samples", "memory", "reason"),
    [
        ([answer()] * 994 + [answer(ok=False)] * 6, None, "error rate"),
        ([answer(total=1.3, llm=0.9)] * 100, None, "overhead"),
        ([answer(llm=None, total=0.31)] * 100, None, "overhead"),
        ([answer()] * 100, [400.0] * 40 + [500.0] * 10, "memory"),
        ([answer()] * 100 + [{"kind": "limit", "ok": False}], None, "limit"),
        ([], None, "no requests"),
    ],
)
def test_the_pass_rule_fails_each_criterion(samples, memory, reason) -> None:
    verdict = passrule.evaluate(samples, memory)
    assert not verdict.passed and any(reason in r for r in verdict.reasons), verdict.reasons


def test_a_refusal_without_an_llm_call_is_server_time() -> None:
    free = {"kind": "answer", "ok": True, "total_s": 0.5, "llm_s": None, "refusal": "input_guard", "llm_free": True}
    verdict = passrule.evaluate([free] * 100, abuse=True)
    assert verdict.overhead_p95_s == 0.5 and not verdict.passed


def test_refusals_are_counted_apart_and_fail_a_measuring_run() -> None:
    refused = {"kind": "answer", "ok": True, "total_s": 5.0, "llm_s": None, "refusal": "search_only"}
    verdict = passrule.evaluate([answer()] * 90 + [refused] * 10)
    assert not verdict.passed and verdict.refusal_rate == 0.1 and abs(verdict.overhead_p95_s - 0.1) < 1e-9
    assert passrule.evaluate([answer()] * 90 + [refused] * 10, abuse=True).passed


def test_sessions_per_address_are_counted_wholly_inside_a_window() -> None:
    inside = [{"kind": "open", "start": 10.0 + i * 0.01, "end": 10.5 + i * 0.01} for i in range(4)]
    straddling = [{"kind": "open", "start": 69.9, "end": 70.2}]
    assert passrule.most_opened_in_a_window(inside + straddling) == 4
    assert not passrule.evaluate([answer()] * 10 + inside, session_limit=3, abuse=True).passed
    assert passrule.evaluate([answer()] * 10 + inside, session_limit=4, abuse=True).passed


def test_the_achieved_rate_is_checked() -> None:
    timed = [{**answer(), "t": 1000.0 + i * 0.1} for i in range(101)]  # 10 q/s
    assert passrule.evaluate(timed, min_rate=9.0).passed
    verdict = passrule.evaluate(timed, min_rate=50.0)
    assert not verdict.passed and abs(verdict.rate_per_s - 10.0) < 1e-6


@hsettings(max_examples=50)
@given(st.lists(st.fixed_dictionaries({"ok": st.booleans(), "total_s": st.floats(0, 100), "llm_s": st.none() | st.floats(0, 100)}), max_size=50))
def test_the_pass_rule_judges_any_run(samples) -> None:
    verdict = passrule.evaluate(samples)
    assert verdict.passed in (True, False) and 0 <= verdict.error_rate <= 1


@pytest.mark.parametrize(("cell", "mb"), [(412.5, 412.5), ("412.5MiB / 1GiB", 412.5), ("1.5GiB / 4GiB", 1536.0), ("512KiB / 1GiB", 0.5)])
def test_memory_cells_read_as_megabytes(cell, mb) -> None:
    assert passrule.megabytes(cell) == mb


def test_the_pass_rule_cli_reads_files(tmp_path) -> None:
    run = tmp_path / "run.jsonl"
    run.write_text("\n".join(json.dumps(answer()) for _ in range(20)) + "\n", encoding="utf-8")
    assert passrule.main([str(run)]) == 0
    other = tmp_path / "run.2.jsonl"
    other.write_text(json.dumps(answer(ok=False)) + "\n", encoding="utf-8")
    assert passrule.main([str(run), str(other)]) == 1  # one error in 21 from the second process
    run.write_text("[1]\n", encoding="utf-8")
    assert passrule.main([str(run)]) == 2


# --- the smoke profile ------------------------------------------------------------------------


@pytest.mark.db
@pytest.mark.redis
async def test_a_smoke_run_through_the_app_passes(panel_app, maint_db) -> None:  # noqa: F811
    from app.main import create_app
    from app.services.ops.loadtest_seed import seed

    settings = panel_app.state.settings.model_copy(update={"fake_profile": "load"})
    seeded = await seed(maint_db, settings, "https://loadtest.localhost")
    app = create_app(settings)
    samples: list[dict] = []
    async with app.router.lifespan_context(app):
        chat_origin = app.state.widget_sessions._rules.chat_origin
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False, client=("198.18.1.7", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="https://api.test") as client:

            async def visitor(i: int) -> None:
                opened = await client.post(
                    "/v1/widget/sessions",
                    json={"key": seeded.key, "embed_origin": "https://loadtest.localhost", "subject_id": str(uuid.uuid4()),
                          "human_check_token": f"load-pass-{uuid.uuid4().hex}"},
                    headers={"Origin": chat_origin},
                )
                assert opened.status_code == 201, opened.text
                token = opened.json()["session_token"]
                for k in range(3):  # later questions have history: none may be rewritten at the LLM's pace
                    n = i * 10 + k
                    start = time.perf_counter()
                    response = await client.post(
                        "/v1/chat/messages", json={"message": f"Lisans öğrencileri için harç ücreti ödeme takvimi nedir {marker(n)}"},
                        headers={"Origin": chat_origin, "Authorization": f"Bearer {token}"},
                    )
                    total = time.perf_counter() - start
                    frames = [b.split("\n") for b in response.text.split("\n\n") if b.startswith("event: ")]
                    names = [f[0].removeprefix("event: ") for f in frames]
                    replaced = [json.loads(f[1].removeprefix("data: ")) for f in frames if f[0] == "event: replace"]
                    reason = replaced[0].get("reason") if replaced else None
                    samples.append({"kind": "answer", "ok": response.status_code == 200 and names[-1:] == ["done"] and "error" not in names,
                                    "total_s": total, "refusal": reason, "llm_s": llm_seconds(n) if reason is None else None})

            await asyncio.gather(*(visitor(i) for i in range(5)))
    verdict = passrule.evaluate(samples)
    assert verdict.requests == 15 and verdict.error_rate == 0 and verdict.refusal_rate == 0, samples
    # Only the answer call is paced: a follow-up rewritten at the LLM's pace (~1.8 s) would show
    # here. The 300 ms criterion itself is for the full runs (docs/perf), not this shared machine.
    assert verdict.overhead_p95_s is not None and verdict.overhead_p95_s < 1.0, samples
