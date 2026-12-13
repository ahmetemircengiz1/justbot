"""Follow-up question condensing (RAG-020...RAG-022).

The memory is the last three question-answer pairs of the same conversation,
masked as stored; a conversation idle for 30 minutes is closed and brings no
memory. A question that depends on the conversation ("peki ya yaz okulunda?",
"bunun son gunu ne?") is rewritten by the LLM into one standalone question with
the short versioned `condense` prompt. An independent question makes no LLM
call. The rewrite must be one line of at most 300 characters; anything else,
an error or a timeout, and the original question is used.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.i18n.messages import Lang
from app.models.chat import Conversation, Message
from app.prompts import load_prompt
from app.providers.base import ProviderError
from app.providers.llm import GenerationConfig, LLMMessage, LLMProvider, LLMRequest, ThinkingLevel, TokenUsage
from app.services.rag.prompt import LANGUAGE_NAMES, escape, unescape_model_text
from app.services.text.normalize import fold

logger = logging.getLogger(__name__)

PROMPT_NAME = "condense"
PROMPT_VERSION = 1
HISTORY_TURNS = 3
IDLE_TIMEOUT = timedelta(minutes=30)
MAX_CONDENSED_CHARS = 300
SHORT_QUESTION_WORDS = 6
SIMILAR_TO_PREVIOUS = 0.6
MAX_HISTORY_CHARS = 600  # each question and answer in the condense prompt
CONDENSE_FAILED = "condense_failed"

# RAG-021: a question that starts with a conjunction or holds a pointing word leans on the
# conversation. The words are compared folded (diacritics removed, lower case).
_STARTERS = ("peki", "ya", "and", "what about", "how about")
_POINTERS = frozenset(
    "o bu su bunun onun sunun bunu onu sunu buna ona suna bunda onda bundan ondan bunlar onlar "
    "bunlarin onlarin orasi burasi orada burada it its this that these those they them".split()
)
_WORD_RE = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True)
class Turn:
    question: str  # masked, as stored
    answer: str


@dataclass(frozen=True)
class CondenseSettings:
    temperature: float = 1.0
    thinking_level: ThinkingLevel = "minimal"
    max_output_tokens: int = 256
    timeout_ms: int = 2000


def condense_settings(settings: Settings) -> CondenseSettings:
    return CondenseSettings(
        temperature=settings.llm_temperature,
        thinking_level=settings.llm_thinking_level,
        timeout_ms=settings.condense_timeout_ms,
    )


@dataclass
class Condensed:
    question: str
    condensed: bool = False  # True: the LLM's rewrite is used
    flags: list[str] = field(default_factory=list)
    usage: TokenUsage | None = None
    prompt_version: str | None = None


def conversation_is_open(last_activity_at: datetime, expires_at: datetime, now: datetime) -> bool:
    """RAG-020: closed after 30 minutes without activity, or at its hard expiry."""
    return now - last_activity_at < IDLE_TIMEOUT and now < expires_at


async def load_history(
    session: AsyncSession,
    institution_id: uuid.UUID,
    bot_id: uuid.UUID,
    conversation_id: uuid.UUID,
    now: datetime,
) -> list[Turn]:
    """The last three question-answer pairs of an open conversation, oldest first. The session
    must be a tenant session; institution and bot are filtered explicitly as well."""
    conversation = (
        await session.execute(
            select(Conversation.last_activity_at, Conversation.expires_at).where(
                Conversation.id == conversation_id,
                Conversation.institution_id == institution_id,
                Conversation.bot_id == bot_id,
            )
        )
    ).one_or_none()
    if conversation is None or not conversation_is_open(conversation.last_activity_at, conversation.expires_at, now):
        return []
    rows = (
        await session.execute(
            select(Message.role, Message.text_masked)
            .where(
                Message.conversation_id == conversation_id,
                Message.institution_id == institution_id,
                Message.bot_id == bot_id,
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(HISTORY_TURNS * 2 + 1)
        )
    ).all()
    turns: list[Turn] = []
    answer: str | None = None
    for role, text in rows:  # newest first: an answer, then the question it answered
        if role == "assistant":
            answer = text
        elif answer is not None:
            turns.append(Turn(text, answer))
            answer = None
        if len(turns) == HISTORY_TURNS:
            break
    return list(reversed(turns))


def needs_condensing(question: str, history: Sequence[Turn], similarity_to_previous: float | None = None) -> bool:
    """RAG-021: there is history, and the question is short, starts with a conjunction, holds a
    pointing word, or is close to the previous question."""
    if not history:
        return False
    folded = fold(question)
    words = _WORD_RE.findall(folded)
    if len(words) <= SHORT_QUESTION_WORDS:
        return True
    text = " ".join(words)
    if any(text == s or text.startswith(s + " ") for s in _STARTERS):
        return True
    if any(word in _POINTERS for word in words):
        return True
    return similarity_to_previous is not None and similarity_to_previous >= SIMILAR_TO_PREVIOUS


def _clip(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= MAX_HISTORY_CHARS else flat[: MAX_HISTORY_CHARS - 1] + "…"


def build_condense_request(question: str, history: Sequence[Turn], lang: Lang, settings: CondenseSettings) -> LLMRequest:
    prompt = load_prompt(PROMPT_NAME, PROMPT_VERSION)
    turns = "\n".join(
        f"<turn>\n<question>{escape(_clip(t.question))}</question>\n<answer>{escape(_clip(t.answer))}</answer>\n</turn>"
        for t in history
    )
    user = f"<conversation>\n{turns}\n</conversation>\n<question>{escape(_clip(question))}</question>"
    return LLMRequest(
        system=prompt.render(language=LANGUAGE_NAMES[lang]),
        messages=(LLMMessage("user", user),),
        config=GenerationConfig(
            temperature=settings.temperature,
            max_output_tokens=settings.max_output_tokens,
            thinking_level=settings.thinking_level,
        ),
        prompt_version=prompt.label,
    )


def accept_rewrite(text: str) -> str | None:
    """The rewrite if it is one plain line of at most 300 characters; otherwise None."""
    candidate = unescape_model_text(text).strip().strip("\"'“”`")
    if not candidate or "\n" in candidate or len(candidate) > MAX_CONDENSED_CHARS:
        return None
    if "<" in candidate or ">" in candidate:
        return None  # a tag or the answer marker: not a question
    return candidate


async def condense(
    llm: LLMProvider,
    question: str,
    history: Sequence[Turn],
    lang: Lang,
    settings: CondenseSettings,
    *,
    similarity_to_previous: float | None = None,
) -> Condensed:
    """The question to search with. The question and history must already be masked (SEC-030)."""
    if not needs_condensing(question, history, similarity_to_previous):
        return Condensed(question)
    request = build_condense_request(question, history, lang, settings)
    try:
        async with asyncio.timeout(settings.timeout_ms / 1000):
            result = await llm.generate(request)
    except (ProviderError, TimeoutError) as error:
        kind = getattr(error, "kind", "timeout")
        logger.warning("condense_failed reason=%s", getattr(kind, "value", kind))
        usage = getattr(error, "usage", None)
        return Condensed(question, flags=[CONDENSE_FAILED], usage=usage, prompt_version=request.prompt_version)
    rewrite = accept_rewrite(result.text) if result.finish_reason == "stop" else None
    if rewrite is None:
        logger.warning("condense_failed reason=rejected_output")
        return Condensed(question, flags=[CONDENSE_FAILED], usage=result.usage, prompt_version=request.prompt_version)
    return Condensed(rewrite, condensed=True, usage=result.usage, prompt_version=request.prompt_version)
