"""Load-test providers (EVL-080, #170): a fake LLM with a realistic, predictable pace, and
fakes that keep no per-call history (a history list would read as a memory leak under load).

Only reachable through PROVIDER_MODE=fake with FAKE_PROFILE=load, and settings refuse fake mode
outside local/test, so none of this can answer in production.

The LLM's pace is a pure function of a marker the load client puts in the question (`ltq` and
eight letters a-p, the hex digits of a request number): the client computes the same LLM time
and subtracts it, leaving the server's own overhead (EVL-081). A question without a marker
gets a random pace from the same distribution.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass

from app.providers.fakes import FakeEmbedding, _count_tokens
from app.providers.human_check import HumanCheck, HumanCheckResult
from app.providers.llm import Finished, LLMEvent, LLMProvider, LLMRequest, TextDelta, TokenUsage
from app.providers.load_pace import TOKENS_PER_S, WORDS, number_of, pace
from app.services.rag.prompt import unescape_model_text

TOKEN_PREFIX = "load-pass-"
_QUESTION = re.compile(r"<question>(.*?)</question>", re.DOTALL)


@dataclass
class LoadLLM(LLMProvider):
    model_id: str = "fake-llm-load-1"
    name: str = "fake-llm-load"

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:
        asked = request.messages[-1].text if request.messages else ""
        prompt = request.system + "".join(m.text for m in request.messages)
        version = request.prompt_version or ""
        if not version.startswith("answer"):
            # Condense, expand and the like answer at once: only the answer call is paced, the one
            # the client subtracts (the others would read as server overhead). Condense gets the
            # question back unchanged and expand two alternatives, both as the pipeline accepts
            # them, so j3's extra searches run as they would with a real model.
            reply = _helper_reply(version, asked)
            yield TextDelta(reply)
            yield Finished("stop", TokenUsage(_count_tokens(prompt), _count_tokens(reply)))
            return
        ttft, words = pace(number_of(asked))
        loop = asyncio.get_running_loop()
        start = loop.time()
        text = []
        for i in range(words):
            # Absolute deadlines: the event loop's lag is not added up word after word.
            await asyncio.sleep(max(0.0, start + ttft + i / TOKENS_PER_S - loop.time()))
            word = WORDS[i % len(WORDS)] + (" [S1]." if i == words - 1 else " ")
            text.append(word)
            yield TextDelta(word)
        yield Finished("stop", TokenUsage(_count_tokens(prompt), _count_tokens("".join(text))))


def _helper_reply(version: str, asked: str) -> str:
    found = _QUESTION.findall(asked)
    question = unescape_model_text(found[-1]).strip() if found else asked.strip()
    if version.startswith("expand"):
        stem = question.rstrip("?\uff1f ").strip() or question
        return f"{stem} nedir?\n{stem} hakkında bilgi verir misiniz?"
    return question


@dataclass
class LoadEmbedding(FakeEmbedding):
    """The fake's vectors without its call history."""

    async def embed(self, texts, task):  # type: ignore[override]
        try:
            return await super().embed(texts, task)
        finally:
            self.calls.clear()


@dataclass
class LoadHumanCheck(HumanCheck):
    """Accepts any `load-pass-...` token, solved on `hostname` (the chat page's host); each token
    is still single-use (the gate claims it in Redis)."""

    hostname: str = "localhost"
    name: str = "fake-human-check-load"

    async def verify(self, token: str, *, action: str, remote_ip: str | None = None) -> HumanCheckResult:
        if token.startswith(TOKEN_PREFIX) and len(token) > len(TOKEN_PREFIX):
            return HumanCheckResult(ok=True, hostname=self.hostname)
        return HumanCheckResult(ok=False, reason="invalid_token")
