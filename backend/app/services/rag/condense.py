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
import unicodedata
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
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.llm import GenerationConfig, LLMMessage, LLMProvider, LLMRequest, ThinkingLevel, TokenUsage
from app.services.rag.prompt import LANGUAGE_NAMES, _visible, escape, unescape_model_text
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
HISTORY_ROWS = 40  # newest messages read to find three answered pairs past unanswered questions
CONDENSE_FAILED = "condense_failed"
# Turns whose answer was a guard refusal stay out of the memory: their question was judged unsafe.
EXCLUDED_REFUSALS = frozenset({"input_guard", "output_guard"})

# RAG-021: a question that starts with a conjunction or holds a pointing word leans on the
# conversation. Starters are compared folded; pointers in Turkish lower case with their
# diacritics, so "su" (water) is not "\u015fu". English "that" is left out: it is mostly a
# relative pronoun ("students that transfer").
_STARTERS = ("peki", "ya", "and", "what about", "how about")
_POINTERS = frozenset(
    "o bu \u015fu bunun onun \u015funun bunu onu \u015funu buna ona \u015funa bunda onda bundan ondan "
    "bunlar onlar bunlar\u0131n onlar\u0131n oras\u0131 buras\u0131 orada burada "
    "it its this these those they them".split()
)
_WORD_RE = re.compile(r"\w+", re.UNICODE)
_TAG_RE = re.compile(r"<\s*/?\s*[A-Za-z]")


@dataclass(frozen=True)
class Turn:
    question: str  # masked, as stored
    answer: str


@dataclass(frozen=True)
class CondenseSettings:
    temperature: float = 1.0
    thinking_level: ThinkingLevel = "minimal"
    max_output_tokens: int = 512  # thinking tokens count against it too
    timeout_ms: int = 2000


def condense_settings(settings: Settings) -> CondenseSettings:
    """A rewrite needs no deliberation: the lowest thinking level the model takes (Gemini 3 Pro:
    low; Flash: minimal), whatever the answer pipeline uses. An empty level (a model without
    thinking levels) stays empty."""
    if not settings.llm_thinking_level:
        level: ThinkingLevel = ""
    elif "-pro" in settings.llm_model_id:
        level = "low"
    else:
        level = "minimal"
    # Pro's low level and a model's own default (empty) still think: room for it (OPEN: measure).
    tokens = 512 if level == "minimal" else 1024
    return CondenseSettings(
        temperature=settings.llm_temperature,
        thinking_level=level,
        max_output_tokens=tokens,
        timeout_ms=settings.condense_timeout_ms,
    )


@dataclass
class Condensed:
    question: str
    condensed: bool = False  # True: the LLM's rewrite is used
    flags: list[str] = field(default_factory=list)
    usage: TokenUsage | None = None  # with llm_called: None means unknown, charged at the estimate
    prompt_version: str | None = None
    llm_called: bool = False


def conversation_is_open(last_activity_at: datetime, expires_at: datetime, now: datetime) -> bool:
    """RAG-020: closed after 30 minutes without activity, or at its hard expiry."""
    return now - last_activity_at < IDLE_TIMEOUT and now < expires_at


async def load_history(
    session: AsyncSession,
    institution_id: uuid.UUID,
    bot_id: uuid.UUID,
    conversation_id: uuid.UUID,
    now: datetime,
    *,
    pending_message_id: uuid.UUID | None = None,
) -> list[Turn]:
    """The last three question-answer pairs of an open conversation, oldest first. The session
    must be a tenant session; institution and bot are filtered explicitly as well.

    RAG-020: the conversation is idle 30 minutes after its newest message of either role (a
    question that failed is activity too). The incoming question is no activity yet: a caller
    that stores it before reading the memory passes its id as `pending_message_id`, so it neither
    keeps an idle conversation open nor enters the memory. `now` must be aware."""
    if now.tzinfo is None:
        raise ValueError("now must carry a time zone")
    conversation = (
        await session.execute(
            select(Conversation.expires_at).where(
                Conversation.id == conversation_id,
                Conversation.institution_id == institution_id,
                Conversation.bot_id == bot_id,
            )
        )
    ).one_or_none()
    if conversation is None or now >= conversation.expires_at:
        return []
    rows = (
        await session.execute(
            select(Message.role, Message.text_masked, Message.refusal_reason, Message.created_at)
            .where(
                Message.conversation_id == conversation_id,
                Message.institution_id == institution_id,
                Message.bot_id == bot_id,
                *([Message.id != pending_message_id] if pending_message_id is not None else []),
            )
            # A question and its answer may share created_at (one transaction): the answer sorts
            # as the newer one, so a pair is never split by the random id.
            .order_by(Message.created_at.desc(), (Message.role == "assistant").desc(), Message.id.desc())
            .limit(HISTORY_ROWS)
        )
    ).all()
    # Newest first, a pair is an answer directly followed by the question before it. Messages carry
    # no link to the question they answer, so the chat path asks one question at a time per
    # conversation (#68); two answers in a row mean turns overlapped anyway, and that stretch (up
    # to the next answer) is dropped rather than paired wrongly.
    if not rows or not conversation_is_open(rows[0].created_at, conversation.expires_at, now):
        return []
    # A pair is kept only once the row before its question is an answer (or there is none): a
    # second question before the answer ("U2, U3, A2") leaves open which one was answered, and
    # that pair is dropped rather than paired wrongly.
    turns: list[Turn] = []
    answer: tuple[str, str | None] | None = None
    pending: Turn | None = None
    overlapped = False
    for role, text, refusal_reason, _ in rows:
        if role == "assistant":
            if pending is not None:
                turns.append(pending)
                pending = None
                if len(turns) == HISTORY_TURNS:
                    break
            if answer is not None or overlapped:
                answer, overlapped = None, True  # answers in a row: none of them can be paired
            else:
                answer = (text, refusal_reason)
            continue
        if pending is not None:
            pending = None  # another question before this answer: ambiguous
        elif answer is not None and answer[1] not in EXCLUDED_REFUSALS:
            pending = Turn(text, answer[0])
        answer, overlapped = None, False
    if pending is not None and len(turns) < HISTORY_TURNS:
        turns.append(pending)
    return list(reversed(turns))


def needs_condensing(question: str, history: Sequence[Turn], similarity_to_previous: float | None = None) -> bool:
    """RAG-021: there is history, and the question is short, starts with a conjunction, holds a
    pointing word, or is close to the previous question."""
    if not history or len(question) > MAX_CONDENSED_CHARS:
        return False  # a long question carries its own context; a rewrite could only shorten it
    folded = fold(question)
    words = _WORD_RE.findall(folded)
    if len(words) <= SHORT_QUESTION_WORDS:
        return True
    text = " ".join(words)
    if any(text == s or text.startswith(s + " ") for s in _STARTERS):
        return True
    lowered = question.replace("I", "\u0131").replace("\u0130", "i").lower()
    if any(word in _POINTERS for word in _WORD_RE.findall(lowered)):
        return True
    return similarity_to_previous is not None and similarity_to_previous >= SIMILAR_TO_PREVIOUS


def _clip(text: str) -> str:
    flat = " ".join(_visible(text).split())  # no hidden (bidi, zero-width) text reaches the rewrite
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


def accept_rewrite(text: str, question: str | None = None) -> str | None:
    """The rewrite if it is one plain line of at most 300 characters that is still a question
    (ends with "?", or is the `question` unchanged); otherwise None. A statement is the model
    answering instead of rewriting, and its claims must not become the search query."""
    candidate = unescape_model_text(text).strip().strip("\"'“”`")
    if not candidate or len(candidate) > MAX_CONDENSED_CHARS:
        return None
    if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in candidate):
        return None  # a line break of any kind, a control or a format character (bidi, zero-width)
    if _TAG_RE.search(candidate) or "<<" in candidate or ">>" in candidate:
        return None  # a tag or the answer marker: not a question (a lone "<" in "GANO < 2.00" is fine)
    if not candidate.endswith(("?", "\uff1f")) and candidate != (question or "").strip():
        return None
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
    """The question to search with. The question and history must already be masked (SEC-030).
    A rewrite (`condensed`) is model output built from earlier turns: the caller runs the input
    guard on it again before it is searched or put in the answer prompt."""
    if not needs_condensing(question, history, similarity_to_previous):
        return Condensed(question)
    try:
        request = build_condense_request(question, history, lang, settings)
    except Exception as error:  # a missing prompt file or an unknown language: no call, the question
        logger.warning("condense_failed reason=request_%s", type(error).__name__)
        return Condensed(question, flags=[CONDENSE_FAILED])
    failed = Condensed(question, flags=[CONDENSE_FAILED], prompt_version=request.prompt_version, llm_called=True)
    try:
        async with asyncio.timeout(settings.timeout_ms / 1000):
            result = await llm.generate(request)
    except ProviderError as error:
        logger.warning("condense_failed reason=%s", error.kind.value)
        if error.kind == ProviderErrorKind.QUOTA:
            failed.llm_called = False  # our own budget refused it: nothing went out, nothing to charge
        failed.usage = error.usage if isinstance(error.usage, TokenUsage) else None
        return failed
    except TimeoutError:
        logger.warning("condense_failed reason=timeout")
        return failed  # usage unknown: the provider may still bill the call
    except Exception as error:  # RAG-022: any failure falls back to the question; cancellation still propagates
        logger.warning("condense_failed reason=%s", type(error).__name__)
        return failed
    failed.usage = result.usage
    rewrite = accept_rewrite(result.text, question) if result.finish_reason == "stop" else None
    if rewrite is None:
        logger.warning("condense_failed reason=rejected_output")
        return failed
    return Condensed(
        rewrite, condensed=True, usage=result.usage, prompt_version=request.prompt_version, llm_called=True
    )
