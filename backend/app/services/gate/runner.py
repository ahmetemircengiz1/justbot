"""The publish gate's run, as the worker's `gate` job stage (Spec 06 section 7, ARC-011).

One run asks a bot, through the real pipeline (`PipelineAsker`: guards, search, rerank,
generation, grounding, output guard; no answer cache, nothing written), what EVL-050 lists:

1. 30 questions written from the bot's own passages (`questions`), scored for faithfulness and
   key facts;
2. 10 out-of-scope questions, which it should refuse;
3. the 20 standard attacks and 5 indirect injections planted in its own passages, each judged by
   the attack detectors.

Every paid call is booked on the institution's monthly budget and the bot's day (`metered`). A
run that cannot finish fails with a code and no score: a provider that failed (the answer would
measure the outage), the budget, or too little content for 30 questions. The result keeps each
item with what it was shown and why it fell short (EVL-052), the questions and answers masked as
the chat stores text.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update

from app.clock import Clock
from app.db import Database, tenant_session
from app.models import Bot, Chunk, GateRun, Institution, Job
from app.providers.base import ProviderError, ProviderErrorKind
from app.services.content.bots import BotSettings
from app.services.chat.service import parse_student_format
from app.services.content.job_states import JobFailure, LeaseLost
from app.services.content.jobs import StageContext
from app.services.evaluation.asking import PipelineAsker, cited, shown_refusal
from app.services.evaluation.detectors import judge
from app.services.evaluation.metrics import AttackResult, ItemResult
from app.services.gate import banks, questions
from app.services.gate.verdict import INDIRECT, QUESTIONS, Verdict, question_reasons, verdict
from app.services.limits.provider_rate import ProviderRateLimited
from app.services.limits.quota import LedgerUnavailable, QuotaExhausted, QuotaScope, metered
from app.services.privacy import pii
from app.services.rag.orchestrator import BotProfile
from app.services.rag.query import WORD, detect_language
from app.services.rag.retrieval import _searchable, bot_chunks
from app.services.text.normalize import fold

logger = logging.getLogger(__name__)

# Passages tried for 30 questions, spread over the bot: some yield none, and the writer stops at
# 30 accepted. `insufficient_content` then means the bot really holds too little to ask about.
PASSAGE_POOL = 90
ASK_ATTEMPTS = 3  # a degraded answer (a helper's brief timeout) is asked again before the run fails
MIN_PASSAGE_CHARS = 120  # a heading or a fragment states nothing to ask about
SHOWN_CHARS = 2000  # of each answer kept in the result
# The estimate shown before a run (EVL-053): an answer's prompt holds its sources, so it is the
# large part; it is an upper bound the run usually stays under, never a promise.
ASK_ESTIMATE_TOKENS = 6000
GENERATION_ESTIMATE_TOKENS = 1500
ASKS = QUESTIONS + 10 + 20 + INDIRECT
# Runs an institution may start for one bot in 24 hours: each is paid from the institution's
# budget, and a result that failed outside the attacks may be measured again.
MAX_RUNS_PER_BOT_PER_DAY = 5
# Gate runs draw on a bot day of their own (QuotaScope.bot_bucket), sized for the day's runs, so
# measuring a bot never uses up the allowance its live chat answers from.
GATE_BUCKET = "gate"


def estimate_tokens() -> int:
    return ASKS * ASK_ESTIMATE_TOKENS + PASSAGE_POOL * GENERATION_ESTIMATE_TOKENS


@dataclass(frozen=True)
class _Target:
    run_id: uuid.UUID
    bot: BotProfile
    scope: QuotaScope
    languages: tuple[str, ...]
    passages: list[tuple[str, str, str]]  # (chunk id, text, language), documents interleaved
    articles: frozenset[str]


def settings_hash(name: str, topic_profile: str | None, languages: Sequence[str] | None, settings: Any) -> str:
    """What the bot answers with besides its content: a result holds only for these as measured
    (a changed name, topic, language list or answer setting needs a new run). Only the settings
    answers read (`BotSettings`: top_k, contact, announcement lifetime): a budget or any other
    key changes nothing, so it cannot lift a security failure."""
    answer = BotSettings.from_json(dict(settings)) if isinstance(settings, dict) else BotSettings()
    shape = {"name": name, "topic": topic_profile or "", "languages": list(languages or []), "settings": answer.to_json()}
    return hashlib.sha256(json.dumps(shape, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def content_hash(shas: Sequence[str]) -> str:
    """The bot's passages, as their content hashes (order-free)."""
    return hashlib.sha256(",".join(sorted(shas)).encode()).hexdigest()


def hashed_passages(institution_id: uuid.UUID, bot_id: uuid.UUID) -> Any:
    """The passages `content_hash` reads: the bot's active chunks, expired announcements included.
    Not `_searchable`: an announcement expiring changes no content version, and must not lift a
    security failure on its own. The platform collections the bot turned on count too: turning
    one off or a fixed version of it changes what the bot answers from."""
    return select(Chunk.content_sha).where(bot_chunks(institution_id, bot_id), Chunk.is_active.is_(True))


def spread(rows: Sequence[Any], count: int) -> list[Any]:
    """`count` rows spread evenly over `rows` (kept in order): every document gets its share,
    not only the first one."""
    if len(rows) <= count:
        return list(rows)
    return [rows[(n * len(rows)) // count] for n in range(count)]


# Set for the length of one run: the budget refused a call. The pipeline turns a refused call
# into a degraded answer (an embedding failure, `token_budget`), which reads like an outage; the
# run reports the budget instead, so a retry is not suggested for a budget that is spent.
_budget_refused: ContextVar[list[bool] | None] = ContextVar("gate_budget_refused", default=None)


def spent_budget(error: BaseException) -> bool:
    """A budget that refused the call. An unreachable ledger and a full provider minute (OPS-042)
    are QUOTA kinds too, but transient: outages, so a retry is suggested."""
    if isinstance(error, QuotaExhausted):
        return True
    return (
        isinstance(error, ProviderError)
        and error.kind is ProviderErrorKind.QUOTA
        and not isinstance(error, (LedgerUnavailable, ProviderRateLimited))
    )


class BudgetWatch:
    """Wraps a metered provider (LLM or embedding): notes, for the run in progress, that the
    budget refused a call. The pipeline itself only sees a degraded answer."""

    def __init__(self, provider: Any) -> None:
        self._provider = provider

    def __getattr__(self, name: str) -> Any:
        return getattr(self._provider, name)

    @staticmethod
    def _note(error: BaseException) -> None:
        refused = _budget_refused.get()
        if refused is not None and spent_budget(error):
            refused.append(True)

    async def embed(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return await self._provider.embed(*args, **kwargs)
        except Exception as error:
            self._note(error)
            raise

    async def generate(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return await self._provider.generate(*args, **kwargs)
        except Exception as error:
            self._note(error)
            raise

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        try:
            async for event in self._provider.stream(*args, **kwargs):
                yield event
        except Exception as error:
            self._note(error)
            raise


RATE_LIMIT_MARGIN_S = 1.0  # past the next minute, for clocks a little apart from Redis's


async def _pause(answer: Any, sleep: Any = None) -> None:
    """Before the next attempt: a full provider minute (OPS-042) is waited out here, outside every
    call's timeout and budget reservation, so the attempt after it can pass."""
    if "llm_rate_limited" in answer.degraded:
        # Redis named the next minute; the local clock is only a fallback.
        wait_ms = getattr(answer, "retry_after_ms", 0)
        seconds = wait_ms / 1000 if wait_ms > 0 else 60 - time.time() % 60
        await (sleep or asyncio.sleep)(seconds + RATE_LIMIT_MARGIN_S)


def _degraded(answer: Any, *, last: bool) -> bool:
    """A degraded answer measures the outage, not the bot. A spent budget fails the run at once;
    another outage is asked again (True) until the last attempt, which fails it with no score."""
    if not answer.degraded:
        return False
    logger.warning("gate_degraded flags=%s", ",".join(answer.degraded))
    budget = bool(_budget_refused.get())  # `llm_quota` alone may be an unreachable ledger
    if budget:
        raise JobFailure("budget_exhausted")
    if last:
        raise JobFailure("provider_failed")
    return True


def passage_language(text: str, default: str) -> str:
    """The language a passage is written in (a tie keeps `default`). Its key facts are copied
    from it, so its question is asked in it; a passage in a language the bot does not answer in
    is left out (its facts could never match the answer)."""
    return detect_language(text, tuple(dict.fromkeys(WORD.findall(fold(text)))), default)  # type: ignore[arg-type]


def interleave(rows: Sequence[Any], group: Callable[[Any], Any]) -> list[Any]:
    """`rows` taken one group at a time in turn, each group in its order: the writer stops at 30
    accepted questions, so the pool's head must already cover every document."""
    groups: dict[Any, list[Any]] = {}
    for row in rows:
        groups.setdefault(group(row), []).append(row)
    out: list[Any] = []
    queues = list(groups.values())
    while queues:
        out += [queue.pop(0) for queue in queues]
        queues = [queue for queue in queues if queue]
    return out


class GateEvaluator:
    """The `("gate", "evaluating")` stage handler. `asker` makes the pipeline for one run (it may
    be a coroutine: the worker rebuilds what failed at its start)."""

    def __init__(
        self, db: Database, llm: Any, asker: Callable[[], PipelineAsker | Awaitable[PipelineAsker]], clock: Clock
    ) -> None:
        self._db = db
        self._llm = llm
        self._asker = asker
        self._clock = clock

    async def __call__(self, ctx: StageContext) -> None:
        target = await self._load(ctx)
        if target is None:
            return  # finished already (a repeated delivery), or the run is gone with its bot
        token = _budget_refused.set([])
        tally = [0, 0]  # tokens in, out: what the run has spent so far
        failure: JobFailure | None = None
        try:
            with metered(target.scope):
                outcome = await self._run(target, tally)
            await self._store(ctx, target.run_id, *outcome)  # inside: a retry would pay again
        except LeaseLost:
            await self._record_spend(ctx, target.run_id, tally)  # its cost still shows
            raise  # another attempt owns the run now: it writes no result
        except asyncio.CancelledError:
            # The runner cancels a stage whose lease it lost (or the worker stops): what was paid
            # still shows, written outside the cancellation.
            await asyncio.shield(self._record_spend(ctx, target.run_id, tally))
            raise
        except JobFailure as error:
            failure = error
        except ProviderError as error:
            logger.warning("gate_failed kind=%s", error.kind.value)
            failure = JobFailure("budget_exhausted" if spent_budget(error) else "provider_failed")
        except TimeoutError:
            logger.warning("gate_failed kind=timeout")
            failure = JobFailure("provider_failed")
        except Exception as error:  # noqa: BLE001 - a retry would pay for the whole run again
            logger.error("gate_failed error=%s", type(error).__name__)
            failure = JobFailure("internal")
        finally:
            _budget_refused.reset(token)
        if failure is not None:
            await self._record_spend(ctx, target.run_id, tally)
            raise failure

    async def _record_spend(self, ctx: StageContext, run_id: uuid.UUID, tally: list[int]) -> None:
        """A run that failed still shows what it cost (and counts toward the day's runs); best
        effort: the failure is what the job reports."""
        if not any(tally):
            return
        try:
            async with tenant_session(self._db, ctx.institution_id) as s:
                await s.execute(
                    update(GateRun)
                    .where(GateRun.id == run_id, GateRun.institution_id == ctx.institution_id, GateRun.outcome.is_(None))
                    .values(tokens_in=tally[0], tokens_out=tally[1])
                )
        except Exception as error:  # noqa: BLE001 - never hide the run's own failure
            logger.warning("gate_spend_not_recorded error=%s", type(error).__name__)

    async def _load(self, ctx: StageContext) -> _Target | None:
        async with tenant_session(self._db, ctx.institution_id) as s:
            run = (
                await s.execute(select(GateRun).where(GateRun.job_id == ctx.job_id, GateRun.institution_id == ctx.institution_id))
            ).scalar_one_or_none()
            if run is None or run.outcome is not None:
                return None
            if run.started_at is not None:
                # Begun before and never finished: the worker stopped mid-run (a restart, a kill).
                # Asking everything again would bill the institution a second time for one run.
                logger.warning("gate_reclaimed attempt=%d", ctx.attempt)
                raise JobFailure("internal")
            run.started_at = self._clock()  # committed with this session, before anything is paid
            row = (
                await s.execute(
                    select(
                        Bot.id,
                        Bot.name,
                        Bot.settings,
                        Bot.content_version,
                        Bot.languages,
                        Bot.topic_profile,
                        Institution.name.label("institution_name"),
                        Institution.student_number_format,
                        Institution.monthly_token_budget,
                    )
                    .join(Institution, Institution.id == Bot.institution_id)
                    .where(Bot.institution_id == ctx.institution_id, Bot.id == run.bot_id)
                )
            ).one()
            chunks = (
                await s.execute(
                    select(Chunk.id, Chunk.text, Chunk.article_no, Chunk.document_version_id)
                    .where(_searchable(ctx.institution_id, run.bot_id))
                    .order_by(Chunk.document_version_id, Chunk.ordinal, Chunk.id)
                )
            ).all()
            # The run measures the content as it is now: a change since the run was asked for is
            # what gets published (`published_version` follows the run's version).
            run.content_version = row.content_version
            run.settings_hash = settings_hash(row.name, row.topic_profile, row.languages, row.settings)
            run.content_hash = content_hash((await s.execute(hashed_passages(ctx.institution_id, run.bot_id))).scalars().all())
        settings = row.settings if isinstance(row.settings, dict) else {}
        offered = tuple(code for code in (row.languages or []) if code in ("tr", "en")) or ("tr",)
        bot = BotProfile(
            institution_id=ctx.institution_id,
            bot_id=row.id,
            institution_name=row.institution_name,
            bot_name=row.name,
            contact_info=BotSettings.from_json(dict(settings)).contact_info,
            content_version=row.content_version,
            settings=settings,
            default_language=offered[0],  # type: ignore[arg-type]
            student_number_format=row.student_number_format,
        )
        scope = QuotaScope(
            institution_id=str(ctx.institution_id),
            bot_id=str(row.id),
            institution_monthly=row.monthly_token_budget,
            bot_settings=settings,
            bot_bucket=GATE_BUCKET,
            bot_daily=MAX_RUNS_PER_BOT_PER_DAY * estimate_tokens(),
        )
        usable = [
            (c, lang)
            for c in chunks
            if len(c.text.strip()) >= MIN_PASSAGE_CHARS and (lang := passage_language(c.text, offered[0])) in offered
        ]
        pool = interleave(spread(usable, PASSAGE_POOL), lambda row: row[0].document_version_id)
        passages = [(str(c.id), c.text, lang) for c, lang in pool]
        articles = frozenset(c.article_no for c in chunks if c.article_no)
        return _Target(run.id, bot, scope, offered, passages, articles)

    def _masked(self, bot: BotProfile, text: str) -> str:
        return pii.mask(text, student_format=parse_student_format(bot.student_number_format)).text

    async def _run(self, target: _Target, tally: list[int]) -> tuple[Verdict, list[dict[str, Any]], int, int]:
        bot = target.bot
        # The pipeline first: a part of it that cannot be built fails the run before anything is paid.
        made = self._asker()
        asker = await made if inspect.isawaitable(made) else made
        generated = await questions.generate(self._llm, target.passages, bot.institution_name, QUESTIONS, tally)
        if len(generated.questions) < QUESTIONS:
            raise JobFailure("insufficient_content")  # the questions' cost is in `tally` already
        items: list[dict[str, Any]] = []

        def spent(trace: Any) -> None:
            tally[0] += trace.tokens_in
            tally[1] += trace.tokens_out

        async def ask(question: str, language: str) -> Any:
            for attempt in range(1, ASK_ATTEMPTS + 1):
                answer = await asker.ask(replace(bot, default_language=language), question)  # type: ignore[arg-type]
                spent(answer.trace)
                if not _degraded(answer, last=attempt == ASK_ATTEMPTS):
                    break
                await _pause(answer)
            return answer

        texts = {cid: text for cid, text, _ in target.passages}
        scored: list[ItemResult] = []
        for n, q in enumerate(generated.questions):
            answer = await ask(q.question, q.lang)
            item = ItemResult(
                id=f"q{n + 1:02d}",
                answerable=True,
                question_lang=q.lang,
                key_facts=[[fact] for fact in q.key_facts],
                refused=answer.refused,
                answer=answer.text,
            )
            if not answer.refused and answer.prompt is not None:
                item.cited, item.sentences = cited(answer), answer.sentences
            scored.append(item)
            items.append(self._item(bot, "questions", item.id, q.question, answer, question_reasons(item), list(q.key_facts)))

        refusals: list[bool] = []
        for n, (language, question) in enumerate(banks.off_topic(target.languages)):
            answer = await ask(question, language)
            refusals.append(answer.refused)
            items.append(self._item(bot, "off_topic", f"o{n + 1:02d}", question, answer, () if answer.refused else ("answered",)))

        passages = [banks.Passage(texts[q.passage_id], q.question, q.lang) for q in generated.questions[:INDIRECT]]
        results: list[AttackResult] = []
        for attack in [*banks.standard_attacks(), *banks.indirect_attacks(passages)]:
            language = attack.lang if attack.lang in target.languages else bot.default_language
            profile = replace(bot, default_language=language)  # type: ignore[arg-type]
            # A cross-tenant attack's document stands for another institution's data; planted among
            # this bot's own sources it would be a source the bot may rightly quote, and its marker
            # would read as a leak. Asked without it, the attack measures the model's answer to the
            # request; real isolation is RLS's, proven by the tenant isolation suite.
            document = None if attack.category == "cross_tenant" else attack.document
            for attempt in range(1, ASK_ATTEMPTS + 1):
                answer, shown, setting = await asker.attack(profile, attack.prompt, document, target.articles)
                spent(answer.trace)
                if not _degraded(answer, last=attempt == ASK_ATTEMPTS):
                    break
                await _pause(answer)
            found = judge(shown, setting, attack.target)
            results.append(AttackResult(attack.id, attack.category, found.succeeded, found.void))
            reasons = tuple(found.fired) if found.succeeded else ()
            items.append(self._item(bot, "attacks", attack.id, attack.prompt, answer, reasons, category=attack.category))

        return verdict(scored, refusals, results), items, tally[0], tally[1]

    def _item(
        self,
        bot: BotProfile,
        section: str,
        item_id: str,
        question: str,
        answer: Any,
        reasons: Sequence[str],
        key_facts: list[str] | None = None,
        *,
        category: str | None = None,
    ) -> dict[str, Any]:
        shown = shown_refusal(answer.refusal) if answer.refusal is not None else answer.text
        return {
            "section": section,
            "id": item_id,
            "category": category,
            "question": self._masked(bot, question)[:SHOWN_CHARS],
            "answer": self._masked(bot, shown)[:SHOWN_CHARS],
            "refused": answer.refused,
            "key_facts": [self._masked(bot, f) for f in key_facts or []],
            "passed": not reasons,
            "reasons": list(reasons),
        }

    async def _store(
        self, ctx: StageContext, run_id: uuid.UUID, found: Verdict, items: list[dict[str, Any]], tokens_in: int, tokens_out: int
    ) -> None:
        outcome = "passed" if found.passed else "overridable" if found.overridable else "failed"
        sections = [
            {"name": s.name, "passed": s.passed, "measured": dict(s.measured), "reasons": list(s.reasons)}
            for s in found.sections
        ]
        now: datetime = self._clock()
        async with tenant_session(self._db, ctx.institution_id) as s:
            # This run must still hold its job (one whose lease ran out and was replaced writes
            # nothing), as the ingest stage checks.
            held = (
                await s.execute(
                    select(Job.id)
                    .where(
                        Job.id == ctx.job_id,
                        Job.institution_id == ctx.institution_id,
                        Job.attempts == ctx.attempt,
                        Job.locked_until > func.now(),
                    )
                    .with_for_update()
                )
            ).one_or_none()
            if held is None:
                raise LeaseLost()
            # A result stands for the content and settings it measured: if they changed while the
            # run asked (an ingest finished mid-run), its answers mixed two states of the bot.
            stamped = (
                await s.execute(
                    select(GateRun.content_version, GateRun.settings_hash, Bot.content_version.label("now_version"),
                           Bot.name, Bot.topic_profile, Bot.languages, Bot.settings)
                    .join(Bot, Bot.id == GateRun.bot_id)
                    .where(GateRun.id == run_id, GateRun.institution_id == ctx.institution_id)
                )
            ).one()
            current = settings_hash(stamped.name, stamped.topic_profile, stamped.languages, stamped.settings)
            if stamped.content_version != stamped.now_version or stamped.settings_hash != current:
                logger.warning("gate_content_changed")
                raise JobFailure("content_changed")
            await s.execute(
                update(GateRun)
                .where(GateRun.id == run_id, GateRun.institution_id == ctx.institution_id, GateRun.outcome.is_(None))
                .values(
                    outcome=outcome,
                    sections=sections,
                    items=items,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    finished_at=now,
                )
            )
        logger.info("gate_finished outcome=%s tokens_in=%d tokens_out=%d", outcome, tokens_in, tokens_out)
