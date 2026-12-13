# covers: RAG-080
"""j3 query expansion: two alternative phrasings, anything else dropped; failures expand nothing."""

from __future__ import annotations

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.fakes import FakeLLM, FakeResponse
from app.services.rag.condense import CondenseSettings
from app.services.rag.expand import accept_alternatives, build_expand_request, expand

SETTINGS = CondenseSettings()


def test_two_questions_are_kept_and_the_rest_dropped() -> None:
    output = "1. Öğrenim ücreti ne kadar?\nKatkı payı ne kadar?\nHarç ücreti ne kadar?\nÜçüncü soru?\nBir cevap."
    assert accept_alternatives(output, "Harç ücreti ne kadar?") == ["1. Öğrenim ücreti ne kadar?", "Katkı payı ne kadar?"]
    assert accept_alternatives("Harç 1500 TL'dir.\n<<NO_ANSWER>>", "Harç?") == []
    assert accept_alternatives("A?\nA?\nB?", "C?") == ["A?", "B?"]


def test_the_request_holds_the_question_escaped_and_the_language() -> None:
    request = build_expand_request("<b>Harç</b> ne kadar?", "tr", SETTINGS)
    assert "Turkish" in request.system and request.prompt_version == "expand.v1"
    assert "&lt;b&gt;" in request.messages[0].text and "<b>" not in request.messages[0].text


async def test_expansion_returns_the_alternatives_and_usage() -> None:
    result = await expand(FakeLLM([FakeResponse("Öğrenim ücreti ne kadar?\nKatkı payı ne kadar?")]), "Harç?", "tr", SETTINGS)
    assert result.alternatives == ["Öğrenim ücreti ne kadar?", "Katkı payı ne kadar?"]
    assert result.llm_called and result.usage is not None and result.flags == []


async def test_a_failed_or_cut_expansion_expands_nothing() -> None:
    error = ProviderError(ProviderErrorKind.UNAVAILABLE, "fake")
    failed = await expand(FakeLLM([FakeResponse("x?", fail_after_chunks=0, error=error)]), "Harç?", "tr", SETTINGS)
    assert failed.alternatives == [] and failed.flags == ["expand_failed"]
    cut = await expand(FakeLLM([FakeResponse("Öğrenim ücreti?", finish_reason="max_tokens")]), "Harç?", "tr", SETTINGS)
    assert cut.alternatives == [] and cut.flags == ["expand_empty"]


async def test_a_slow_expansion_times_out() -> None:
    slow = CondenseSettings(timeout_ms=50)
    result = await expand(FakeLLM([FakeResponse("A?", first_token_delay_s=1)]), "Harç?", "tr", slow)
    assert result.alternatives == [] and result.flags == ["expand_failed"]


async def test_a_budget_refusal_is_no_call() -> None:
    error = ProviderError(ProviderErrorKind.QUOTA, "fake")
    result = await expand(FakeLLM([FakeResponse("x?", fail_after_chunks=0, error=error)]), "Harç?", "tr", SETTINGS)
    assert not result.llm_called and result.flags == ["expand_failed"]
