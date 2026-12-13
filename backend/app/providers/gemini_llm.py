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
from collections.abc import AsyncIterator, Callable

import httpx

from app.providers.base import ProviderError, ProviderErrorKind, check_model_id
from app.providers.llm import Finished, FinishReason, LLMEvent, LLMProvider, LLMRequest, TextDelta, TokenUsage
from app.services.http import OutboundBlocked, ResponseTooLarge, read_capped

logger = logging.getLogger(__name__)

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


def _count(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**31:
        return value
    return 0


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
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._deadline_s  # from before the request: waiting for headers counts too
        try:
            built = client.build_request("POST", url, headers=headers, content=json.dumps(self._body(request)))
            response = await asyncio.wait_for(client.send(built, stream=True), self._deadline_s)
        except TimeoutError:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "stream deadline") from None
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "timeout") from None
        except OutboundBlocked:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "outbound blocked") from None
        except ResponseTooLarge:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "response too large") from None
        except httpx.HTTPError as error:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, type(error).__name__) from None
        try:
            if response.status_code != 200:
                await self._raise_for_status(response, deadline)
            async for event in self._events(response, deadline):
                yield event
        except ResponseTooLarge:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "response too large") from None
        except httpx.TimeoutException:
            raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "timeout") from None
        except httpx.HTTPError as error:
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, type(error).__name__) from None
        finally:
            await response.aclose()

    async def _raise_for_status(self, response: httpx.Response, deadline: float) -> None:
        body = b""
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
        try:
            # Read for its error code only, never logged; within what is left of the deadline.
            body = await asyncio.wait_for(read_capped(response, MAX_ERROR_BYTES), remaining)
        except (ResponseTooLarge, httpx.HTTPError, TimeoutError):
            pass  # the status decides the error, not whether its body arrived
        kind = _kind_for(response.status_code)
        if kind == ProviderErrorKind.BAD_REQUEST and _is_auth_error(body):
            kind = ProviderErrorKind.AUTH  # Gemini answers a wrong or revoked key with 400
        logger.warning("llm_call_failed provider=%s status=%d kind=%s", self.name, response.status_code, kind.value)
        raise ProviderError(kind, self.name, f"status {response.status_code}", retry_after_s=_retry_after(response))

    async def _events(self, response: httpx.Response, deadline: float) -> AsyncIterator[LLMEvent]:
        """Text as it comes; the finish only once the stream has ended, because the final usage
        may arrive in an event after the finish reason. The whole stream has one deadline: a
        peer that trickles bytes slower than the per-read timeout still ends in time."""
        loop = asyncio.get_running_loop()
        chunks = _with_final_newline(response)
        total = 0
        produced_text = False
        ended: FinishReason | None = None
        usage = TokenUsage(0, 0)
        buffer = b""
        try:
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise ProviderError(ProviderErrorKind.TIMEOUT, self.name, "stream deadline")
                try:
                    chunk = await asyncio.wait_for(anext(chunks), remaining)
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
                    for text in texts:
                        produced_text = True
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
            error.usage = usage  # tokens already billed: the caller still records them
            raise
        except ResponseTooLarge:
            raise self._with_usage(ProviderErrorKind.UNAVAILABLE, "response too large", usage) from None
        except httpx.TimeoutException:
            raise self._with_usage(ProviderErrorKind.TIMEOUT, "timeout", usage) from None
        except httpx.HTTPError as error:
            raise self._with_usage(ProviderErrorKind.UNAVAILABLE, type(error).__name__, usage) from None
        finally:
            await chunks.aclose()
        if ended is None:
            raise self._with_usage(ProviderErrorKind.UNAVAILABLE, "stream ended without a finish reason", usage)
        yield Finished(ended, usage)

    def _with_usage(self, kind: ProviderErrorKind, detail: str, usage: TokenUsage) -> ProviderError:
        error = ProviderError(kind, self.name, detail)
        error.usage = usage  # tokens already billed: the caller still records them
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
        feedback = payload.get("promptFeedback") or {}
        if not isinstance(feedback, dict):
            raise _Malformed("feedback")
        usage = None
        meta = payload.get("usageMetadata")
        if isinstance(meta, dict):
            output = _count(meta.get("candidatesTokenCount")) + _count(meta.get("thoughtsTokenCount"))
            usage = TokenUsage(_count(meta.get("promptTokenCount")), output)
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
