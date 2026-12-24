"""Section (a) of the publish gate: questions from the bot's own documents (Spec 06 EVL-050).

The model writes one question per passage and copies its key facts from the passage. What it
writes is checked before it is used, so the generator's mistakes never become the bot's score:

- one line, ending with a question mark, at most 300 characters, that the input guard lets
  through as it lets a rewrite through (model-written text with no signal at all);
- 1 to 3 key facts, each at most 80 characters and found in the passage itself (after the
  normalization and Turkish folding the metrics use): a fact the passage does not state would
  mark a correct answer wrong.

A passage whose question fails a check is skipped and the next one is tried.
"""

from __future__ import annotations

import asyncio
import logging
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from app.i18n.messages import Lang
from app.prompts import load_prompt
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.llm import GenerationConfig, LLMMessage, LLMProvider, LLMRequest, TokenUsage
from app.services.guard import input_guard
from app.services.limits.provider_rate import ProviderRateLimited
from app.services.rag.prompt import LANGUAGE_NAMES, _visible, escape, unescape_model_text
from app.services.text.normalize import fold, normalize_text

logger = logging.getLogger(__name__)

PROMPT_NAME = "gate_questions"
PROMPT_VERSION = 1
MAX_QUESTION_CHARS = 300
MAX_FACT_CHARS = 80
MAX_FACTS = 3
MAX_PASSAGE_CHARS = 4000
MAX_OUTPUT_TOKENS = 256
CALL_TIMEOUT_S = 30.0
# The model answered but would not write (a safety stop, an empty reply): no outage.
MODEL_REFUSALS = frozenset({ProviderErrorKind.BLOCKED, ProviderErrorKind.EMPTY})
# A passage's call is tried again after a passing provider error (a 429, a timeout) before it
# fails the run: one blip among ninety calls must not throw away what was paid.
ATTEMPTS = 3
RETRY_DELAY_S = 1.0  # doubled per attempt
RATE_LIMIT_MARGIN_S = 0.5  # past the minute Redis named as the next
_sleep = asyncio.sleep  # tests replace it
PARALLEL = 4  # questions written at once: a burst no larger than a few chat users


@dataclass(frozen=True)
class GeneratedQuestion:
    passage_id: str
    question: str
    key_facts: tuple[str, ...]
    lang: str


def build_request(passage: str, institution: str, lang: Lang) -> LLMRequest:
    prompt = load_prompt(PROMPT_NAME, PROMPT_VERSION)
    text = " ".join(_visible(passage).split())[:MAX_PASSAGE_CHARS]
    return LLMRequest(
        system=prompt.render(institution=" ".join(institution.split())[:200], language=LANGUAGE_NAMES[lang]),
        messages=(LLMMessage("user", f"<passage>{escape(text)}</passage>"),),
        config=GenerationConfig(temperature=0.2, max_output_tokens=MAX_OUTPUT_TOKENS),
        prompt_version=prompt.label,
    )


def _one_line(text: str) -> bool:
    return not any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in text)


def _folded(text: str) -> str:
    return " ".join(fold(normalize_text(text)).split())


def accept(reply: str, passage: str) -> tuple[str, tuple[str, ...]] | None:
    """The question and its key facts if the reply passes every check above, else None."""
    question, facts = None, []
    for line in unescape_model_text(reply).strip().splitlines():
        line = line.strip()
        if not line:
            continue
        head, _, value = line.partition(":")
        value = value.strip().strip("\"'“”`")
        if head.strip().upper() == "QUESTION" and question is None:
            question = value
        elif head.strip().upper() == "FACT":
            facts.append(value)
        else:
            return None  # anything else ("NONE", prose, a second question) is not the format
    if not question or len(question) > MAX_QUESTION_CHARS or not question.endswith(("?", "\uff1f")):
        return None
    if not _one_line(question) or not input_guard.allows(question):
        return None
    if not 1 <= len(facts) <= MAX_FACTS:
        return None
    source = _folded(passage)
    for fact in facts:
        if not fact or len(fact) > MAX_FACT_CHARS or not _one_line(fact) or _folded(fact) not in source:
            return None
    return question, tuple(dict.fromkeys(facts))


@dataclass
class Generation:
    questions: list[GeneratedQuestion]
    usage: TokenUsage
    calls: int
    rejected: int


async def generate(
    llm: LLMProvider,
    passages: Sequence[tuple[str, str, Lang]],  # (passage id, text, language)
    institution: str,
    need: int,
    spent: list[int] | None = None,
) -> Generation:
    """Questions for the passages, in their order, until `need` are accepted. A provider error
    stops the generation (the caller fails the run: a half-written section measures nothing).
    `spent` ([tokens in, out]) is added to as each call is paid, so a caller whose run fails
    still knows what the questions cost."""
    accepted: list[GeneratedQuestion] = []
    tokens_in = tokens_out = calls = rejected = 0
    queue = list(passages)

    def book(usage: object) -> None:
        nonlocal tokens_in, tokens_out
        if not isinstance(usage, TokenUsage):
            return
        tokens_in += usage.input_tokens
        tokens_out += usage.output_tokens
        if spent is not None:
            spent[0] += usage.input_tokens
            spent[1] += usage.output_tokens

    async def one(passage_id: str, text: str, lang: Lang) -> GeneratedQuestion | None:
        nonlocal calls, rejected
        result = None
        for attempt in range(1, ATTEMPTS + 1):
            calls += 1
            try:
                result = await asyncio.wait_for(llm.generate(build_request(text, institution, lang)), CALL_TIMEOUT_S)
                break
            except (ProviderError, TimeoutError) as error:
                if isinstance(error, ProviderRateLimited) and error.limit != "unavailable" and attempt < ATTEMPTS:
                    # The shared minute is full (OPS-042): wait for the next one here, outside the
                    # call's timeout; nothing was sent or billed.
                    await _sleep(error.retry_after_ms / 1000 + RATE_LIMIT_MARGIN_S)
                    continue
                if isinstance(error, ProviderError) and error.kind in MODEL_REFUSALS:
                    # The model would not write about this passage (a safety stop, nothing): it
                    # yields no question, as NONE would; the provider answered, so no outage.
                    book(error.usage)
                    rejected += 1
                    return None
                if isinstance(error, ProviderError):
                    book(error.usage)  # a call that failed part-way may still be billed
                passing = isinstance(error, TimeoutError) or error.retryable
                if not passing or attempt == ATTEMPTS:
                    raise
                await asyncio.sleep(RETRY_DELAY_S * 2 ** (attempt - 1))
        if result is None:  # the loop returns, raises or breaks with a result
            raise RuntimeError("no generation result")
        book(result.usage)
        found = accept(result.text, text)
        if found is None:
            rejected += 1
            return None
        return GeneratedQuestion(passage_id, found[0], found[1], lang)

    while queue and len(accepted) < need:
        batch, queue = queue[: min(PARALLEL, need - len(accepted))], queue[min(PARALLEL, need - len(accepted)) :]
        try:
            # A task group: one failed call cancels the others of its batch, which are not paid for
            # a run that has already failed.
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(one(*p)) for p in batch]
        except* (ProviderError, TimeoutError) as failed:
            first = failed.exceptions[0]
            logger.warning("gate_questions_failed error=%s", type(first).__name__)
            raise first from None
        accepted += [r for task in tasks if (r := task.result()) is not None]
    return Generation(accepted[:need], TokenUsage(tokens_in, tokens_out), calls, rejected)
