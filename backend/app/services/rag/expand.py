"""Query expansion of pipeline j3 (Spec 03 section 9): two alternative phrasings of the masked
question from the LLM, searched beside it and fused by RRF."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from app.prompts import load_prompt
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.llm import GenerationConfig, LLMMessage, LLMProvider, LLMRequest, TokenUsage
from app.services.rag.condense import CondenseSettings, accept_rewrite
from app.services.rag.prompt import LANGUAGE_NAMES, escape
from app.services.text.normalize import normalize_text

logger = logging.getLogger(__name__)

PROMPT_NAME = "expand"
PROMPT_VERSION = 1
MAX_ALTERNATIVES = 2


@dataclass
class Expansion:
    alternatives: list[str] = field(default_factory=list)
    usage: TokenUsage | None = None
    llm_called: bool = False
    prompt_version: str | None = None
    flags: list[str] = field(default_factory=list)


def build_expand_request(question: str, lang: str, settings: CondenseSettings) -> LLMRequest:
    prompt = load_prompt(PROMPT_NAME, PROMPT_VERSION)
    return LLMRequest(
        system=prompt.render(language=LANGUAGE_NAMES[lang]),
        messages=(LLMMessage("user", f"<question>{escape(question)}</question>"),),
        config=GenerationConfig(
            temperature=settings.temperature,
            max_output_tokens=settings.max_output_tokens,
            thinking_level=settings.thinking_level,
        ),
        prompt_version=prompt.label,
    )


def accept_alternatives(text: str, question: str) -> list[str]:
    """At most two plain questions, none the question itself; anything else is dropped. An
    alternative is model output: it only widens the search, never reaches the answer prompt."""
    found: list[str] = []
    for line in normalize_text(text).split("\n"):
        candidate = accept_rewrite(line.strip())
        if candidate and candidate != question.strip() and candidate not in found:
            found.append(candidate)
        if len(found) == MAX_ALTERNATIVES:
            break
    return found


async def expand(llm: LLMProvider, question: str, lang: str, settings: CondenseSettings) -> Expansion:
    """Any failure gives no alternatives: j3 then searches as j2 does."""
    try:
        request = build_expand_request(question, lang, settings)
    except Exception as error:
        logger.warning("expand_failed reason=request_%s", type(error).__name__)
        return Expansion(flags=["expand_failed"])
    result = Expansion(llm_called=True, prompt_version=request.prompt_version)
    try:
        async with asyncio.timeout(settings.timeout_ms / 1000):
            answer = await llm.generate(request)
    except ProviderError as error:
        logger.warning("expand_failed reason=%s", error.kind.value)
        if error.kind == ProviderErrorKind.QUOTA:
            result.llm_called = False  # our own budget refused it: nothing went out, nothing to charge
        result.usage = error.usage if isinstance(error.usage, TokenUsage) else None
        result.flags.append("expand_failed")
        return result
    except Exception as error:  # timeout or transport: cancellation still propagates
        logger.warning("expand_failed reason=%s", type(error).__name__)
        result.flags.append("expand_failed")
        return result
    result.usage = answer.usage
    if answer.finish_reason == "stop":
        result.alternatives = accept_alternatives(answer.text, question)
    if not result.alternatives:
        result.flags.append("expand_empty")
    return result
