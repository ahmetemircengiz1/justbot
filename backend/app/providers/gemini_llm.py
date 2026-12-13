"""Gemini streaming generation adapter (RAG-090...RAG-093, SEC-080).

One `streamGenerateContent?alt=sse` call per answer through the shared outbound
client: https only, allowlisted host, no redirects, response capped at the
transport and again per call. The key travels in the `x-goog-api-key` header,
never in the URL, and never appears in a log line, an error or its detail.

Events are read line by line. Every line and the whole stream are bounded, a
malformed event or a stream that ends without a finish reason is an error,
and "thought" parts are never passed on. A safety block before any text is a
`blocked` error; after text it ends the stream with `finish_reason=blocked`, so
the caller can withdraw what it buffered.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TypeVar

import httpx

from app.providers.base import ProviderError, ProviderErrorKind, check_model_id
from app.providers.llm import Finished, FinishReason, LLMEvent, LLMProvider, LLMRequest, TextDelta, TokenUsage
from app.services.http import OutboundBlocked, ResponseTooLarge, read_capped

logger = logging.getLogger(__name__)
T = TypeVar("T")

API_BASE = "https://generativelanguage.googleapis.com/v1beta"
MAX_STREAM_BYTES = 1024 * 1024  # 700 output tokens are a few KB; events repeat little metadata
MAX_LINE_BYTES = 256 * 1024
MAX_ERROR_BYTES = 64 * 1024
MAX_RETRY_AFTER_S = 300.0
DEFAULT_DEADLINE_S = 30.0
_AUTH_REASONS = frozenset({"API_KEY_INVALID", "API_KEY_EXPIRED", "API_KEY_SERVICE_BLOCKED"})
_AUTH_STATUSES = frozenset({"UNAUTHENTICATED", "PERMISSION_DENIED"})
_MODEL_ID = re.compile(r"[a-z0-9][a-z0-9.-]{0,79}")

_FINISH: dict[str, FinishReason] = {"STOP": "stop", "MAX_TOKENS": "max_tokens"}
_BLOCKED = frozenset({"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"})


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("retry-after", "")
    if raw.isascii() and raw.isdigit():
        return min(float(raw), MAX_RETRY_AFTER_S)
    return None


def _kind_for(status: int) -> ProviderErrorKind:
    if status == 429:
        return ProviderErrorKind.RATE_LIMITED
    if status in (401, 403):
        return ProviderErrorKind.AUTH
    if status in (408, 504):
        return ProviderErrorKind.TIMEOUT
    if status >= 500:
        return ProviderErrorKind.UNAVAILABLE
    return ProviderErrorKind.BAD_REQUEST


def check_thinking_level(model_id: str, level: str) -> None:
    """thinkingLevel is a Gemini 3 parameter: older models take a token budget and reject it, and
    Gemini 3 Pro takes low or high only. A wrong pair would fail every answer with a 400, so the
    adapter refuses to be built with one (processes that never call the LLM are not affected)."""
    if not level:
        return
    if not model_id.startswith("gemini-3"):
        raise ValueError("LLM_THINKING_LEVEL is for Gemini 3 models; leave it empty for this LLM_MODEL_ID")
    if "-pro" in model_id and level not in ("low", "high"):
        raise ValueError("LLM_THINKING_LEVEL for a Gemini 3 Pro model must be low, high or empty")


def _not_billed(error: ProviderError) -> ProviderError:
    """The call was refused before any generation: zero usage, known (not the unknown None)."""
    error.usage = TokenUsage(0, 0)
    return error


def _count(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**31:
        return value
    return None


async def _with_final_newline(response: httpx.Response) -> AsyncIterator[bytes]:
    async for chunk in response.aiter_bytes():
        yield chunk
    yield b"\n"  # the last event may arrive without its newline


def _is_auth_error(body: bytes) -> bool:
    try:
        error = json.loads(body)["error"]
        if error.get("status") in _AUTH_STATUSES:
            return True
        return any(isinstance(d, dict) and d.get("reason") in _AUTH_REASONS for d in error.get("details") or [])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return False


class _WaitBudget:
    """Seconds the call may spend waiting on the provider, in total. Time the consumer spends
    between events (sentence buffering, a slow client) is not counted: it is not the provider's."""

    def __init__(self, seconds: float) -> None:
        self.left = seconds

    async def wait(self, awaitable: Awaitable[T]) -> T:
        """A spent budget times out at the first wait (`wait_for` with a timeout of 0 or less)."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            return await asyncio.wait_for(awaitable, self.left)
        finally:
            self.left -= loop.time() - started


class _Malformed(ValueError):
    pass


class GeminiLLM(LLMProvider):
    name = "gemini-llm"

    def __init__(
        self, api_key: str, model_id: str, client: Callable[[], httpx.AsyncClient], *, deadline_s: float = DEFAULT_DEADLINE_S
    ) -> None:
        if not api_key:
            raise ValueError("the LLM adapter needs an API key")
        check_model_id(model_id)
        if not _MODEL_ID.fullmatch(model_id):
            raise ValueError("model id has characters that cannot stand in a URL path")
        if not 1.0 <= deadline_s <= 600.0:
            raise ValueError("stream deadline out of range")
        self._key = api_key
        self._client = client
        self._deadline_s = deadline_s
        self.model_id = model_id

    def __repr__(self) -> str:  # the key never shows up in a repr, a log or a traceback
        return f"GeminiLLM(model_id={self.model_id!r})"

    def _body(self, request: LLMRequest) -> dict[str, object]:
        config = request.config
        generation: dict[str, object] = {
            "temperature": config.temperature,
            "maxOutputTokens": config.max_output_tokens,
            "candidateCount": 1,
        }
        if config.stop_sequences:
            generation["stopSequences"] = list(config.stop_sequences)
        if config.thinking_level:
            generation["thinkingConfig"] = {"thinkingLevel": config.thinking_level}
        return {
            "systemInstruction": {"parts": [{"text": request.system}]},
            "contents": [{"role": m.role, "parts": [{"text": m.text}]} for m in request.messages],
            "generationConfig": generation,
        }

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        url = f"{API_BASE}/models/{self.model_id}:streamGenerateContent?alt=sse"
        headers = {"x-goog-api-key": self._key, "content-type": "application/json", "accept": "text/event-stream"}
        client = self._client()
        budget = _WaitBudget(self._deadline_s)  # waiting for headers counts too
        try:
            built = client.build_request("POST", url, headers=headers, content=json.dumps(self._body(request)))
            response = await budget.wait(client.send(built, stream=True))
        except TimeoutError:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "stream deadline") from None
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "timeout") from None
        except OutboundBlocked:
            raise _not_billed(ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "outbound blocked")) from None
        except ResponseTooLarge:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "response too large") from None
        except httpx.ConnectError:
            # Never reached the provider: nothing was generated, nothing billed.
            raise _not_billed(ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "ConnectError")) from None
        except httpx.HTTPError as error:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, type(error).__name__) from None
        try:
            if response.status_code != 200:
                await self._raise_for_status(response, budget)
            async for event in self._events(response, budget):
                yield event
        except ResponseTooLarge:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "response too large") from None
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "timeout") from None
        except httpx.HTTPError as error:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, type(error).__name__) from None
        finally:
            await response.aclose()

    async def _raise_for_status(self, response: httpx.Response, budget: _WaitBudget) -> None:
        body = b""
        try:
            # Read for its error code only, never logged; within what is left of the budget.
            body = await budget.wait(read_capped(response, MAX_ERROR_BYTES))
        except (ResponseTooLarge, httpx.HTTPError, TimeoutError):
            pass  # the status decides the error, not whether its body arrived
        kind = _kind_for(response.status_code)
        if kind == ProviderErrorKind.BAD_REQUEST and _is_auth_error(body):
            kind = ProviderErrorKind.AUTH  # Gemini answers a wrong or revoked key with 400
        logger.warning("llm_call_failed provider=%s status=%d kind=%s", self.name, response.status_code, kind.value)
        # Refused before generating (an error status instead of a stream): not billed.
        raise _not_billed(ProviderError(kind, self.name, f"status {response.status_code}", retry_after_s=_retry_after(response)))

    async def _events(self, response: httpx.Response, budget: _WaitBudget) -> AsyncIterator[LLMEvent]:
        """Text as it comes; the finish only once the stream has ended, because the final usage
        may arrive in an event after the finish reason. Waiting on the provider has one budget
        for the whole call: a peer that trickles bytes slower than the per-read timeout still
        ends in time. An error after text was passed on is marked partial (never retried)."""
        chunks = _with_final_newline(response)
        total = 0
        produced_text = False
        ended: FinishReason | None = None
        usage: TokenUsage | None = None  # unknown until the provider reports it
        buffer = b""
        try:
            while True:
                try:
                    chunk = await budget.wait(anext(chunks))
                except StopAsyncIteration:
                    break
                except TimeoutError:
                    raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "stream deadline") from None
                total += len(chunk)
                if total > MAX_STREAM_BYTES:
                    raise ResponseTooLarge("stream too large")
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    try:
                        outcome = self._line(line.rstrip(b"\r"))
                    except (_Malformed, ValueError, KeyError, TypeError, RecursionError):
                        raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "malformed event") from None
                    if outcome is None:
                        continue
                    texts, finish, block, usage_now = outcome
                    usage = usage_now or usage
                    if ended is not None:
                        continue  # after the finish only the usage counts
                    if not block:  # the text of a blocked candidate is never passed on
                        for text in texts:
                            produced_text = produced_text or bool(text.strip())  # whitespace is no answer
                            yield TextDelta(text)
                    if block:
                        if not produced_text:
                            raise ProviderError(ProviderErrorKind.BLOCKED, self.name, "blocked")
                        ended = "blocked"
                    elif finish is not None:
                        if not produced_text:  # e.g. the whole budget went to thinking: no answer at all
                            raise ProviderError(ProviderErrorKind.EMPTY, self.name, f"no text, finish {finish}")
                        ended = finish
                if len(buffer) > MAX_LINE_BYTES:
                    raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "event too long")
        except ProviderError as error:
            if ended is None:
                error.usage = usage  # tokens already billed: the caller still records them
                error.partial = produced_text
                raise
            self._log_trailing_failure(error.detail)
        except ResponseTooLarge:
            if ended is None:
                raise self._with_usage(ProviderErrorKind.UNAVAILABLE, "response too large", usage, produced_text) from None
            self._log_trailing_failure("response too large")
        except httpx.TimeoutException:
            if ended is None:
                raise self._with_usage(ProviderErrorKind.TIMEOUT, "timeout", usage, produced_text) from None
            self._log_trailing_failure("timeout")
        except httpx.HTTPError as error:
            if ended is None:
                raise self._with_usage(ProviderErrorKind.UNAVAILABLE, type(error).__name__, usage, produced_text) from None
            self._log_trailing_failure(type(error).__name__)
        finally:
            await chunks.aclose()
        if ended is None:
            raise self._with_usage(ProviderErrorKind.UNAVAILABLE, "stream ended without a finish reason", usage, produced_text)
        yield Finished(ended, usage)  # None when the provider never reported a count

    def _stream_error(self, error: object) -> ProviderError:
        """An error the provider sent inside a started stream (HTTP 200): mapped like a status."""
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, int) and not isinstance(code, bool) and 400 <= code <= 599:
            kind = _kind_for(code)
        else:
            kind = ProviderErrorKind.UNAVAILABLE
        if kind == ProviderErrorKind.BAD_REQUEST and _is_auth_error(json.dumps({"error": error}).encode()):
            kind = ProviderErrorKind.AUTH
        logger.warning("llm_stream_error provider=%s code=%s kind=%s", self.name, code if isinstance(code, int) else "-", kind.value)
        return ProviderError(kind, self.name, f"stream error {code if isinstance(code, int) else '-'}")

    def _log_trailing_failure(self, detail: str) -> None:
        # The answer had already finished: a failure while reading on for the last usage report
        # does not withdraw it. The usage stays what was seen (None = unknown, charged at the estimate).
        logger.warning("llm_stream_trailing_failure provider=%s detail=%s", self.name, detail)

    def _with_usage(self, kind: ProviderErrorKind, detail: str, usage: TokenUsage | None, partial: bool) -> ProviderError:
        error = ProviderError(kind, self.name, detail)
        error.usage = usage  # tokens already billed: the caller still records them
        error.partial = partial  # text already passed on: a retry would repeat it
        return error

    def _line(self, line: bytes) -> tuple[list[str], FinishReason | None, bool, TokenUsage | None] | None:
        """One SSE line: None for blank lines and comments, else (texts, finish, blocked, usage)."""
        if not line.startswith(b"data:"):
            if line and not line.startswith(b":") and not line.startswith((b"event:", b"id:", b"retry:")):
                raise _Malformed("unexpected line")
            return None
        payload = json.loads(line[5:].strip())
        if not isinstance(payload, dict):
            raise _Malformed("event")
        if "error" in payload:
            raise self._stream_error(payload["error"])
        feedback = payload.get("promptFeedback") or {}
        if not isinstance(feedback, dict):
            raise _Malformed("feedback")
        usage = None
        meta = payload.get("usageMetadata")
        if isinstance(meta, dict):
            # Known only when the prompt count and an output count are reported: early chunks may
            # carry the prompt count alone, which is unknown output, never zero (the last known
            # pair stays). A reply of thoughts only reports thoughtsTokenCount without candidates.
            prompt_tokens = _count(meta.get("promptTokenCount"))
            outputs = [_count(meta.get(key)) for key in ("candidatesTokenCount", "thoughtsTokenCount")]
            if prompt_tokens is not None and any(n is not None for n in outputs):
                usage = TokenUsage(prompt_tokens, sum(n or 0 for n in outputs))
        if feedback.get("blockReason"):
            return [], None, True, usage
        candidates = payload.get("candidates") or []
        if not isinstance(candidates, list) or len(candidates) > 1:
            raise _Malformed("candidates")
        if not candidates:
            return [], None, False, usage
        candidate = candidates[0]
        if not isinstance(candidate, dict):
            raise _Malformed("candidate")
        texts: list[str] = []
        content = candidate.get("content") or {}
        if not isinstance(content, dict):
            raise _Malformed("content")
        parts = content.get("parts") or []
        if not isinstance(parts, list):
            raise _Malformed("parts")
        for part in parts:
            if not isinstance(part, dict):
                raise _Malformed("part")
            text = part.get("text")
            if part.get("thought") is True or text is None:
                continue  # a thought summary or a non-text part is never shown
            if not isinstance(text, str):
                raise _Malformed("text")
            if text:
                texts.append(text)
        reason = candidate.get("finishReason")
        if reason is None:
            return texts, None, False, usage
        if not isinstance(reason, str):
            raise _Malformed("finish")
        if reason in _BLOCKED:
            return texts, None, True, usage
        return texts, _FINISH.get(reason, "other"), False, usage
