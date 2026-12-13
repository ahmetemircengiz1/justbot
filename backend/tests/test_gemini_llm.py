# covers: RAG-090, RAG-093, SEC-080
"""Gemini streaming adapter: request shape, SSE parsing, error mapping, size limits, no key leaks."""

from __future__ import annotations

import asyncio
import json
import logging
import os

import httpx
import pytest

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.gemini_llm import MAX_LINE_BYTES, MAX_STREAM_BYTES, GeminiLLM
from app.providers.llm import Finished, GenerationConfig, LLMMessage, LLMRequest, TextDelta, TokenUsage
from app.services.http import build_client

HOST = "generativelanguage.googleapis.com"
KEY = "test-secret-key-123"
MODEL = "gemini-3.1-flash-lite-001"
REQUEST = LLMRequest(
    system="SYSTEM", messages=(LLMMessage("user", "<question>q</question>"),),
    config=GenerationConfig(temperature=0.5, max_output_tokens=300, thinking_level="low"),
)


def event(text: str | None = None, finish: str | None = None, usage: dict | None = None, **extra) -> bytes:
    candidate: dict = {}
    if text is not None:
        candidate["content"] = {"role": "model", "parts": [{"text": text}]}
    if finish is not None:
        candidate["finishReason"] = finish
    payload: dict = {"candidates": [candidate]} if candidate else {}
    if usage is not None:
        payload["usageMetadata"] = usage
    payload |= extra
    return b"data: " + json.dumps(payload).encode() + b"\r\n\r\n"


def sse(*events: bytes, status: int = 200, headers: dict | None = None):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, headers=headers or {}, stream=httpx.ByteStream(b"".join(events)))

    return handler, seen


def adapter(handler) -> tuple[GeminiLLM, httpx.AsyncClient]:
    client = build_client([HOST], 5, 32 * 1024 * 1024, transport=httpx.MockTransport(handler))
    return GeminiLLM(KEY, MODEL, lambda: client), client


async def collect(llm: GeminiLLM, request: LLMRequest = REQUEST) -> list:
    return [e async for e in llm.stream(request)]


USAGE = {"promptTokenCount": 120, "candidatesTokenCount": 9, "thoughtsTokenCount": 4}


async def test_request_shape_key_in_header_and_text_streamed() -> None:
    handler, seen = sse(event("Staj "), event("20 iş günüdür [S1]."), event(finish="STOP", usage=USAGE))
    llm, client = adapter(handler)
    async with client:
        events = await collect(llm)
    assert events == [TextDelta("Staj "), TextDelta("20 iş günüdür [S1]."), Finished("stop", TokenUsage(120, 13))]
    request = seen[0]
    assert str(request.url) == f"https://{HOST}/v1beta/models/{MODEL}:streamGenerateContent?alt=sse"
    assert request.headers["x-goog-api-key"] == KEY and KEY not in str(request.url)
    body = json.loads(request.content)
    assert body["systemInstruction"] == {"parts": [{"text": "SYSTEM"}]}
    assert body["contents"] == [{"role": "user", "parts": [{"text": "<question>q</question>"}]}]
    assert body["generationConfig"] == {
        "temperature": 0.5, "maxOutputTokens": 300, "candidateCount": 1, "thinkingConfig": {"thinkingLevel": "low"},
    }


async def test_the_default_thinking_level_is_left_to_the_model() -> None:
    handler, seen = sse(event("a", finish="STOP"))
    llm, client = adapter(handler)
    request = LLMRequest(system="s", messages=(LLMMessage("user", "u"),), config=GenerationConfig(stop_sequences=("X",)))
    async with client:
        await collect(llm, request)
    generation = json.loads(seen[0].content)["generationConfig"]
    assert "thinkingConfig" not in generation and generation["stopSequences"] == ["X"]


async def test_thought_parts_are_never_passed_on() -> None:
    thought = {"candidates": [{"content": {"parts": [{"text": "secret plan", "thought": True}, {"text": "Cevap."}]}}]}
    handler, _ = sse(b"data: " + json.dumps(thought).encode() + b"\n\n", event(finish="STOP"))
    llm, client = adapter(handler)
    async with client:
        events = await collect(llm)
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Cevap."]


@pytest.mark.parametrize(("reason", "finish"), [("STOP", "stop"), ("MAX_TOKENS", "max_tokens"), ("OTHER", "other"), ("LANGUAGE", "other")])
async def test_finish_reasons_map(reason, finish) -> None:
    handler, _ = sse(event("a"), event(finish=reason))
    llm, client = adapter(handler)
    async with client:
        events = await collect(llm)
    assert events[-1] == Finished(finish, None)


async def test_a_chunk_split_inside_a_line_is_joined() -> None:
    raw = event("bölünmüş metin", finish="STOP")

    class Split(httpx.AsyncByteStream):
        async def __aiter__(self):
            for i in range(0, len(raw), 7):
                yield raw[i:i + 7]

    llm, client = adapter(lambda r: httpx.Response(200, stream=Split()))
    async with client:
        events = await collect(llm)
    assert events == [TextDelta("bölünmüş metin"), Finished("stop", None)]


@pytest.mark.parametrize("reason", ["SAFETY", "RECITATION", "PROHIBITED_CONTENT", "SPII", "BLOCKLIST"])
async def test_a_block_before_any_text_is_a_blocked_error(reason) -> None:
    handler, _ = sse(event(finish=reason))
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.BLOCKED and not caught.value.retryable


async def test_a_prompt_block_is_a_blocked_error() -> None:
    handler, _ = sse(event(promptFeedback={"blockReason": "SAFETY"}))
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.BLOCKED


async def test_a_block_after_text_ends_the_stream_as_blocked() -> None:
    handler, _ = sse(event("Kısmi "), event("metin", finish="SAFETY"), event("asla", finish="STOP"))
    llm, client = adapter(handler)
    async with client:
        events = await collect(llm)
    assert events == [TextDelta("Kısmi "), Finished("blocked", None)]  # the blocked event's text is dropped


async def test_text_carried_by_a_blocking_event_is_never_passed_on() -> None:
    handler, _ = sse(event("alıntılanan metin", finish="RECITATION"))
    llm, client = adapter(handler)
    seen: list = []
    async with client:
        with pytest.raises(ProviderError) as caught:
            async for item in llm.stream(REQUEST):
                seen.append(item)
    assert caught.value.kind == ProviderErrorKind.BLOCKED and seen == []


@pytest.mark.parametrize(
    ("status", "kind"),
    [(400, ProviderErrorKind.BAD_REQUEST), (401, ProviderErrorKind.AUTH), (403, ProviderErrorKind.AUTH),
     (404, ProviderErrorKind.BAD_REQUEST), (429, ProviderErrorKind.RATE_LIMITED), (500, ProviderErrorKind.UNAVAILABLE),
     (503, ProviderErrorKind.UNAVAILABLE), (504, ProviderErrorKind.TIMEOUT)],
)
async def test_status_maps_to_error_kind_without_the_body_or_key(status, kind, caplog) -> None:
    handler, _ = sse(b'{"error": {"message": "API key ' + KEY.encode() + b' invalid"}}', status=status, headers={"retry-after": "7"})
    llm, client = adapter(handler)
    caplog.set_level(logging.DEBUG)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == kind and caught.value.retry_after_s == 7.0
    assert KEY not in str(caught.value) and KEY not in caught.value.detail and KEY not in caplog.text


async def test_a_status_error_keeps_its_kind_when_the_body_stalls() -> None:
    class Stalls(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"error":'
            raise httpx.ReadTimeout("stalled")

    llm, client = adapter(lambda r: httpx.Response(429, headers={"retry-after": "30"}, stream=Stalls()))
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.RATE_LIMITED and caught.value.retry_after_s == 30.0


@pytest.mark.parametrize("payload", [
    b"data: {not json}\n\n", b"data: []\n\n", b"data: {\"candidates\": \"x\"}\n\n",
    b"data: {\"candidates\": [{}, {}]}\n\n", b"data: {\"candidates\": [{\"content\": {\"parts\": [{\"text\": 5}]}}]}\n\n",
    b"data: {\"candidates\": [{\"finishReason\": 3}]}\n\n", b"garbage line\n\n",
    b"data: " + b"[" * 100_000 + b"\n\n",
])
async def test_malformed_events_are_unavailable(payload) -> None:
    handler, _ = sse(payload, event("ok", finish="STOP"))  # a valid end follows: the bad event alone must fail
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE and caught.value.retryable


async def test_a_last_event_without_its_newline_still_counts() -> None:
    handler, _ = sse(event("Cevap."), event(finish="STOP").rstrip(b"\r\n"))
    llm, client = adapter(handler)
    async with client:
        events = await collect(llm)
    assert events == [TextDelta("Cevap."), Finished("stop", None)]


async def test_whitespace_only_is_no_answer() -> None:
    handler, _ = sse(event("\n"), event(" ", finish="MAX_TOKENS"))
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.EMPTY and not caught.value.partial


@pytest.mark.parametrize("reason", ["STOP", "MAX_TOKENS"])
async def test_a_finish_without_any_text_is_an_error(reason) -> None:
    thinking_only = {"candidates": [{"content": {"parts": [{"text": "plan", "thought": True}]}, "finishReason": reason}],
                     "usageMetadata": {"promptTokenCount": 10, "thoughtsTokenCount": 300}}
    handler, _ = sse(b"data: " + json.dumps(thinking_only).encode() + b"\n\n")
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.EMPTY and not caught.value.retryable
    assert caught.value.usage == TokenUsage(10, 300)  # billed thinking still reaches the ledger
    assert caught.value.detail.startswith("no text")


async def test_usage_sent_after_the_finish_is_the_one_reported() -> None:
    final = {"promptTokenCount": 120, "candidatesTokenCount": 30, "thoughtsTokenCount": 8}
    handler, _ = sse(event("Cevap.", finish="STOP", usage={"promptTokenCount": 120}), event(usage=final),
                     event("sonradan gelen metin"))
    llm, client = adapter(handler)
    async with client:
        events = await collect(llm)
    assert events == [TextDelta("Cevap."), Finished("stop", TokenUsage(120, 38))]


async def test_slow_headers_count_against_the_deadline() -> None:
    async def slow_headers(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200, stream=httpx.ByteStream(event("x", finish="STOP")))

    client = build_client([HOST], 60, 32 * 1024 * 1024, transport=httpx.MockTransport(slow_headers))
    llm = GeminiLLM(KEY, MODEL, lambda: client, deadline_s=1.0)
    started = asyncio.get_running_loop().time()
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.TIMEOUT and asyncio.get_running_loop().time() - started < 3.0


async def test_a_slow_error_body_is_cut_at_the_deadline_and_keeps_its_status_kind() -> None:
    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                await asyncio.sleep(0.3)
                yield b" "

    client = build_client([HOST], 60, 32 * 1024 * 1024, transport=httpx.MockTransport(lambda r: httpx.Response(503, stream=Trickle())))
    llm = GeminiLLM(KEY, MODEL, lambda: client, deadline_s=1.0)
    started = asyncio.get_running_loop().time()
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE and asyncio.get_running_loop().time() - started < 3.0


async def test_a_failure_mid_stream_carries_the_usage_seen_so_far() -> None:
    class Breaks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event("ilk", usage={"promptTokenCount": 50, "candidatesTokenCount": 3})
            raise httpx.RemoteProtocolError("reset")

    llm, client = adapter(lambda r: httpx.Response(200, stream=Breaks()))
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE and caught.value.usage == TokenUsage(50, 3)
    assert caught.value.partial and not caught.value.retryable  # a retry would repeat "ilk"


async def test_a_malformed_event_after_text_is_partial() -> None:
    handler, _ = sse(event("ilk "), b"data: {broken\n\n", event(finish="STOP"))
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.detail == "malformed event" and caught.value.partial and not caught.value.retryable


async def test_a_failure_before_any_usage_report_leaves_the_usage_unknown() -> None:
    class Stalls(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b": thinking\n"
            await asyncio.sleep(30)
            yield b""

    client = build_client([HOST], 60, 32 * 1024 * 1024, transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Stalls())))
    llm = GeminiLLM(KEY, MODEL, lambda: client, deadline_s=1.0)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.TIMEOUT and caught.value.usage is None  # unknown, not zero


async def test_a_failure_before_any_text_stays_retryable() -> None:
    class Breaks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b": keepalive\n"
            raise httpx.RemoteProtocolError("reset")

    llm, client = adapter(lambda r: httpx.Response(200, stream=Breaks()))
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert not caught.value.partial and caught.value.retryable


async def test_time_the_consumer_holds_the_stream_does_not_count() -> None:
    handler, _ = sse(event("Bir. "), event("İki. "), event("Üç.", finish="STOP"))
    client = build_client([HOST], 5, 32 * 1024 * 1024, transport=httpx.MockTransport(handler))
    llm = GeminiLLM(KEY, MODEL, lambda: client, deadline_s=1.0)
    events = []
    async with client:
        async for e in llm.stream(REQUEST):
            events.append(e)
            await asyncio.sleep(0.6)  # a slow client: 1.8 s in total, the provider waited almost none
    assert events[-1] == Finished("stop", None) and len(events) == 4


async def test_a_trickling_stream_ends_at_the_deadline() -> None:
    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event("başlangıç ")
            while True:
                await asyncio.sleep(0.2)
                yield b": still here\n"

    client = build_client([HOST], 5, 32 * 1024 * 1024, transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Trickle())))
    llm = GeminiLLM(KEY, MODEL, lambda: client, deadline_s=1.0)
    started = asyncio.get_running_loop().time()
    async with client:
        seen = []
        with pytest.raises(ProviderError) as caught:
            async for e in llm.stream(REQUEST):
                seen.append(e)
    assert seen == [TextDelta("başlangıç ")] and caught.value.kind == ProviderErrorKind.TIMEOUT
    assert asyncio.get_running_loop().time() - started < 3.0


async def test_one_stalled_read_ends_at_the_deadline() -> None:
    class Stalls(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event("ilk ")
            await asyncio.sleep(30)  # one read that outlasts the whole deadline
            yield event(finish="STOP")

    client = build_client([HOST], 60, 32 * 1024 * 1024, transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Stalls())))
    llm = GeminiLLM(KEY, MODEL, lambda: client, deadline_s=1.0)
    started = asyncio.get_running_loop().time()
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.TIMEOUT and asyncio.get_running_loop().time() - started < 3.0


@pytest.mark.parametrize(("body", "kind"), [
    ({"error": {"code": 400, "status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}}, ProviderErrorKind.AUTH),
    ({"error": {"code": 400, "status": "UNAUTHENTICATED"}}, ProviderErrorKind.AUTH),
    ({"error": {"code": 400, "status": "INVALID_ARGUMENT", "details": [{"reason": "OTHER"}, "x"]}}, ProviderErrorKind.BAD_REQUEST),
    ({"error": "text"}, ProviderErrorKind.BAD_REQUEST),
    ([1, 2], ProviderErrorKind.BAD_REQUEST),
])
async def test_a_bad_key_answered_with_400_is_an_auth_error(body, kind) -> None:
    handler, _ = sse(json.dumps(body).encode(), status=400)
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == kind


async def test_comments_and_event_fields_are_ignored() -> None:
    handler, _ = sse(b": keepalive\n", b"event: message\n", event("x", finish="STOP"))
    llm, client = adapter(handler)
    async with client:
        assert (await collect(llm))[-1].finish_reason == "stop"


async def test_a_stream_without_a_finish_reason_is_an_error() -> None:
    handler, _ = sse(event("yarım"))
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE


async def test_an_oversize_stream_is_cut() -> None:
    handler, _ = sse(*[event("x" * 1000)] * (MAX_STREAM_BYTES // 1000 + 2), event(finish="STOP"))
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE


async def test_an_endless_line_is_cut() -> None:
    handler, _ = sse(b"data: " + b"a" * (MAX_LINE_BYTES + 10))
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE and caught.value.detail == "event too long"


@pytest.mark.parametrize(
    ("error", "kind"),
    [(httpx.ConnectTimeout("t"), ProviderErrorKind.TIMEOUT), (httpx.ReadTimeout("t"), ProviderErrorKind.TIMEOUT),
     (httpx.ConnectError("c"), ProviderErrorKind.UNAVAILABLE), (httpx.RemoteProtocolError("p"), ProviderErrorKind.UNAVAILABLE)],
)
async def test_transport_errors_map_to_kinds(error, kind) -> None:
    def handler(request):
        raise error

    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == kind


async def test_a_timeout_mid_stream_is_a_timeout() -> None:
    class Stalls(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event("ilk ")
            raise httpx.ReadTimeout("stalled")

    llm, client = adapter(lambda r: httpx.Response(200, stream=Stalls()))
    async with client:
        seen = []
        with pytest.raises(ProviderError) as caught:
            async for e in llm.stream(REQUEST):
                seen.append(e)
    assert seen == [TextDelta("ilk ")] and caught.value.kind == ProviderErrorKind.TIMEOUT


async def test_host_outside_the_allowlist_is_blocked() -> None:
    client = build_client(["other.example.com"], 5, 1000, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    llm = GeminiLLM(KEY, MODEL, lambda: client)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE


def test_key_never_shows_in_repr() -> None:
    llm = GeminiLLM(KEY, MODEL, lambda: None)  # type: ignore[arg-type,return-value]
    assert KEY not in repr(llm)


@pytest.mark.parametrize("deadline", [0.5, 601.0])
def test_the_stream_deadline_is_bounded(deadline) -> None:
    with pytest.raises(ValueError):
        GeminiLLM(KEY, MODEL, lambda: None, deadline_s=deadline)  # type: ignore[arg-type,return-value]


@pytest.mark.parametrize(("key", "model"), [
    ("", MODEL), (KEY, "gemini-flash-latest"), (KEY, "gemini-3.1-flash-lite"), (KEY, "../x-001"), (KEY, "m-001?alt=json"),
])
def test_construction_is_checked(key, model) -> None:
    with pytest.raises(ValueError):
        GeminiLLM(key, model, lambda: None)  # type: ignore[arg-type,return-value]


def test_real_mode_builds_the_gemini_adapter() -> None:
    from app.config import Settings
    from app.providers import build_llm
    from tests.test_config import HTTPS

    settings = Settings(_env_file=None, **(HTTPS | {"llm_model_id": MODEL, "gemini_api_key": KEY}))
    built = build_llm(settings.model_copy(update={"llm_stream_timeout_seconds": 12.0}), None)
    assert isinstance(built, GeminiLLM) and built.model_id == MODEL and built._deadline_s == 12.0


@pytest.mark.live
async def test_live_a_short_grounded_answer() -> None:
    """Real model, only on the user's request (CON-040)."""
    from app.config import Settings
    from app.services.rag.prompt import build_answer_prompt, generation_settings
    from tests.test_rerank import candidate

    settings = Settings()
    key = settings.gemini_api_key.get_secret_value() or os.environ.get("GEMINI_API_KEY", "")
    if not key or not settings.llm_model_id:
        pytest.skip("GEMINI_API_KEY or LLM_MODEL_ID is not set")
    client = build_client([HOST], 30, 4 * 1024 * 1024)
    llm = GeminiLLM(key, settings.llm_model_id, lambda: client)
    prompt = build_answer_prompt(
        institution="Yıldız Teknik Üniversitesi", bot_name="Öğrenci İşleri", question_masked="Zorunlu staj kaç iş günü?",
        candidates=[candidate(0, "Zorunlu staj süresi 20 iş günüdür.")], lang="tr", pipeline="j2",
        generation=generation_settings(settings),
    )
    async with client:
        events = await collect(llm, prompt.request)
    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert events[-1].finish_reason == "stop" and "20" in text and "[S1]" in text


async def test_a_usage_report_without_an_output_count_is_unknown_not_zero() -> None:
    class Breaks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event("ilk", usage={"promptTokenCount": 40, "candidatesTokenCount": 2})
            yield event(" ikinci", usage={"promptTokenCount": 50})  # output count missing
            raise httpx.RemoteProtocolError("reset")

    llm, client = adapter(lambda r: httpx.Response(200, stream=Breaks()))
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.usage == TokenUsage(40, 2)  # the last complete report, never (50, 0)

    class PromptOnly(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event("ilk", usage={"promptTokenCount": 50, "candidatesTokenCount": "x"})
            raise httpx.RemoteProtocolError("reset")

    llm, client = adapter(lambda r: httpx.Response(200, stream=PromptOnly()))
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.usage is None


async def test_a_failure_after_the_finish_keeps_the_answer() -> None:
    class ResetsAfterFinish(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event("Staj 20 gündür.", usage={"promptTokenCount": 9, "candidatesTokenCount": 4})
            yield event(finish="STOP")
            raise httpx.RemoteProtocolError("reset")

    llm, client = adapter(lambda r: httpx.Response(200, stream=ResetsAfterFinish()))
    async with client:
        events = await collect(llm)
    assert events[-1] == Finished("stop", TokenUsage(9, 4))

    class StallsAfterFinish(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event("Staj 20 gündür.")
            yield event(finish="STOP")
            await asyncio.sleep(30)
            yield b""

    client = build_client([HOST], 60, 32 * 1024 * 1024, transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=StallsAfterFinish())))
    llm = GeminiLLM(KEY, MODEL, lambda: client, deadline_s=1.0)
    async with client:
        events = await collect(llm)
    assert events[-1] == Finished("stop", None)


def test_a_thinking_level_needs_a_gemini_3_model_when_the_adapter_is_built() -> None:
    from app.config import Settings
    from app.providers import build_llm
    from tests.test_config import HTTPS

    base = HTTPS | {"gemini_api_key": KEY}
    older = Settings(_env_file=None, **(base | {"llm_model_id": "gemini-2.5-flash-lite-001"}))  # loads: workers boot
    with pytest.raises(ValueError, match="LLM_THINKING_LEVEL"):
        build_llm(older, None)
    assert build_llm(older.model_copy(update={"llm_thinking_level": ""}), None) is not None
    assert build_llm(Settings(_env_file=None, **(base | {"llm_model_id": MODEL})), None) is not None
    pro = Settings(_env_file=None, **(base | {"llm_model_id": "gemini-3-pro-001"}))
    for level in ("minimal", "medium"):
        with pytest.raises(ValueError, match="Pro"):
            build_llm(pro.model_copy(update={"llm_thinking_level": level}), None)
    assert build_llm(pro.model_copy(update={"llm_thinking_level": "low"}), None) is not None


@pytest.mark.parametrize(("error", "kind"), [
    ({"code": 429, "status": "RESOURCE_EXHAUSTED"}, ProviderErrorKind.RATE_LIMITED),
    ({"code": 503, "status": "UNAVAILABLE"}, ProviderErrorKind.UNAVAILABLE),
    ({"code": 400, "status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}, ProviderErrorKind.AUTH),
    ({"code": 400, "status": "INVALID_ARGUMENT"}, ProviderErrorKind.BAD_REQUEST),
    ({"code": "x"}, ProviderErrorKind.UNAVAILABLE),
    ("boom", ProviderErrorKind.UNAVAILABLE),
])
async def test_an_error_event_inside_the_stream_keeps_its_kind(error, kind) -> None:
    handler, _ = sse(b"data: " + json.dumps({"error": error}).encode() + b"\n\n")
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == kind and not caught.value.partial


async def test_an_error_event_after_text_is_partial() -> None:
    handler, _ = sse(event("ilk "), b"data: " + json.dumps({"error": {"code": 429}}).encode() + b"\n\n")
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.RATE_LIMITED and caught.value.partial and not caught.value.retryable


async def test_a_call_refused_before_generation_has_zero_usage_not_unknown() -> None:
    handler, _ = sse(status=429)
    llm, client = adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.kind == ProviderErrorKind.RATE_LIMITED and caught.value.usage == TokenUsage(0, 0)

    def refuses(request):
        raise httpx.ConnectError("refused")

    llm, client = adapter(refuses)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.usage == TokenUsage(0, 0)

    def resets(request):
        raise httpx.RemoteProtocolError("reset after sending")

    llm, client = adapter(resets)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await collect(llm)
    assert caught.value.usage is None  # the request may have been taken: unknown

