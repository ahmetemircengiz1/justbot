"""Knowledge gaps (RAG-141, issue #114): questions the bot could not answer, clustered per bot.

An answer marks its question as a gap when it ended in a refusal for want of an answer
(`GAP_REFUSAL_REASONS`) or got a thumbs-down. `GapClusterer` runs hourly in the worker: it embeds
those questions (masked again with the institution's current format, booked on its budget) and
puts each in the open gap of its bot holding a member at least `SIMILARITY` cosine-close (single link),
or starts a new gap with it as the anchor.

No text is copied: a member points at the answer and at the question before it, and the panel
reads the masked question from `messages`, masked again on the way out. Members of an expired
conversation are not shown and go with it; a gap left without members is deleted.

`GapBrowser` lists them for the panel (Editor+); resolving a gap writes an institution note on its
bot (the sources service, with all its checks) and closes the gap, audited.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import and_, delete, distinct, exists, func, or_, select, text, true, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.clock import Clock
from app.db import Database, tenant_session, unscoped_session
from app.errors import ProblemError
from app.ids import is_public_id, public_id, uuid7
from app.models import Bot, Document, Institution
from app.models.chat import (
    GAP_REFUSAL_REASONS,
    Conversation,
    Feedback,
    KnowledgeGap,
    KnowledgeGapMember,
    Message,
)
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.embedding import EmbeddingProvider, EmbeddingTask
from app.services.audit.chain import record as audit_record
from app.services.chat.service import parse_student_format
from app.services.content.sources import SourceCreated, SourceService
from app.services.identity.members import TenantPrincipal
from app.services.content.chunking import count_tokens
from app.services.limits.quota import LedgerUnavailable, QuotaExhausted, QuotaScope, metered
from app.services.privacy import pii

logger = logging.getLogger(__name__)

SIMILARITY = 0.9  # RAG-141: a question joins a gap at cosine similarity >= 0.9
MAX_DISTANCE = 1.0 - SIMILARITY
CLUSTER_EVERY = timedelta(hours=1)  # Spec 07: hourly
BATCH = 100  # answers per bot per read, and at most per call
CALL_TOKENS = 20_000  # per call, as `embedding_batch_tokens` for ingestion
PROBE_TEXT = "probe"  # fixed, no user data: tells a rejected question from a broken provider
PLACE_LOCK_TIMEOUT_MS = 200  # under deadlock_timeout (1 s): the pass, not the asker, gives way
BATCHES_PER_PASS = 10  # per bot: a busy bot's backlog drains instead of starving the oldest
INSTITUTIONS_PER_PASS = 200
MAX_GAPS_LISTED = 100
QUESTIONS_PER_GAP = 3
QUESTION_CHARS = 300
STATUSES = ("open", "resolved")

_BACKLOG = text("SELECT institution_id FROM knowledge_gap_backlog(:limit)")
# One pass at a time across the workers: each runs the loop, one does the (paid) work.
PASS_LOCK = "knowledge_gaps:pass"
PASS_LOCK_TTL = timedelta(minutes=50)
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
_RENEW = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('pexpire', KEYS[1], ARGV[2]) else return 0 end"


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


def _masked(value: str, student_format: re.Pattern[str] | None, limit: int | None = None) -> str:
    # Masked whole, then cut: a cut first could leave half an address the masker misses.
    points = list(pii.mask(value, student_format=student_format).text)
    if limit is None or len(points) <= limit:
        return "".join(points)
    return "".join(points[:limit]) + "…"


def pending_answers(institution_id: uuid.UUID, now: datetime, limit: int | None = None, *, bot_id: uuid.UUID | None = None):
    """Answers of live conversations that mark a gap and are in none yet, each with the question
    asked just before it, newest first: an old answer that cannot be embedded never holds back
    the ones after it."""
    answer = aliased(Message)
    asked = aliased(Message)
    question = (
        select(asked.id, asked.text_masked)
        .where(
            asked.conversation_id == answer.conversation_id,
            asked.institution_id == answer.institution_id,
            asked.role == "user",
            asked.created_at <= answer.created_at,
        )
        .order_by(asked.created_at.desc(), asked.id.desc())
        .limit(1)
        .lateral("question")
    )
    return (
        select(
            answer.id.label("answer_id"),
            answer.bot_id,
            answer.created_at,
            question.c.id.label("question_id"),
            question.c.text_masked.label("question"),
        )
        .join(
            Conversation,
            and_(Conversation.id == answer.conversation_id, Conversation.institution_id == answer.institution_id),
        )
        .outerjoin(question, true())  # none before it: still listed, then marked as looked at
        .outerjoin(Feedback, and_(Feedback.message_id == answer.id, Feedback.institution_id == answer.institution_id))
        .where(
            answer.institution_id == institution_id,
            answer.role == "assistant",
            Conversation.expires_at > now,
            or_(answer.refusal_reason.in_(GAP_REFUSAL_REASONS), Feedback.rating == "down"),
            ~exists().where(KnowledgeGapMember.answer_message_id == answer.id),
            *([answer.bot_id == bot_id] if bot_id is not None else []),
        )
        .order_by(answer.created_at.desc(), answer.id.desc())
        .limit(limit)
    )


def pending_bots(institution_id: uuid.UUID, now: datetime):
    pending = pending_answers(institution_id, now).subquery()
    return select(distinct(pending.c.bot_id))


class GapClusterer:
    def __init__(
        self,
        db: Database,
        embedding: EmbeddingProvider,
        clock: Clock,
        *,
        redis: Redis | None = None,
        batch: int = BATCH,
        call_tokens: int = CALL_TOKENS,
        lock_ttl: timedelta = PASS_LOCK_TTL,
    ) -> None:
        self._call_tokens = call_tokens
        self._db = db
        self._embedding = embedding
        self._clock = clock
        self._redis = redis
        self._batch = batch
        self._lock_ttl = lock_ttl
        self._lost = asyncio.Event()  # set when the pass lock is lost; never without Redis

    async def run_once(self, *, institutions: int = INSTITUTIONS_PER_PASS) -> int:
        """One pass over the institutions with answers not clustered yet; returns members added.
        With Redis, a pass another worker is running is skipped (no question embedded twice)."""
        if self._redis is None:
            return await self._pass(institutions)
        token = secrets.token_hex(16)
        ttl = int(self._lock_ttl.total_seconds() * 1000)
        if not await self._redis.set(PASS_LOCK, token, nx=True, px=ttl):
            return 0
        self._lost = asyncio.Event()
        keeper = asyncio.create_task(self._keep(token, ttl))
        try:
            return await self._pass(institutions)
        finally:
            keeper.cancel()
            await asyncio.gather(keeper, return_exceptions=True)
            await asyncio.shield(self._redis.eval(_RELEASE, 1, PASS_LOCK, token))

    async def _keep(self, token: str, ttl: int) -> None:
        """Renews the pass lock while the pass runs (a pass may outlast one lock period). Once it
        is lost (expired, Redis gone), the pass stops after its current batch: another worker
        may hold it by then."""
        assert self._redis is not None
        while True:
            await asyncio.sleep(ttl / 3000)
            try:
                renewed = await self._redis.eval(_RENEW, 1, PASS_LOCK, token, ttl)
            except Exception:  # noqa: BLE001 - unsure is lost: the safe side
                renewed = 0
            if not renewed:
                logger.warning("knowledge_gap_pass_lock_lost")
                self._lost.set()
                return

    async def _pass(self, institutions: int) -> int:
        async with unscoped_session(self._db) as s:
            pending = list((await s.execute(_BACKLOG, {"limit": institutions})).scalars())
        added = 0
        for institution_id in pending:
            try:
                added += await self.cluster(institution_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("knowledge_gap_cluster_failed institution_id=%s", institution_id)
        return added

    async def cluster(self, institution_id: uuid.UUID) -> int:
        now = self._clock()
        async with tenant_session(self._db, institution_id) as s:
            institution = (
                await s.execute(
                    select(Institution.student_number_format, Institution.monthly_token_budget).where(
                        Institution.id == institution_id
                    )
                )
            ).one_or_none()
            if institution is None:
                return 0
            bots = list((await s.execute(pending_bots(institution_id, now))).scalars())
            settings = {
                b.id: dict(b.settings or {})
                for b in (await s.execute(select(Bot.id, Bot.settings).where(Bot.id.in_(bots)))).all()
            } if bots else {}
        student_format = parse_student_format(institution.student_number_format)
        added = 0
        for bot_id in bots:
            scope = QuotaScope(
                institution_id=str(institution_id),
                bot_id=str(bot_id),
                institution_monthly=int(institution.monthly_token_budget or 0),
                bot_settings=settings.get(bot_id, {}),
            )
            for _ in range(BATCHES_PER_PASS):
                if self._lost.is_set():
                    return added
                async with tenant_session(self._db, institution_id) as s:
                    rows = (await s.execute(pending_answers(institution_id, now, self._batch, bot_id=bot_id))).all()
                # The provider is called with no transaction open (async rule); masked again first (SEC-030).
                usable = {row.answer_id for row in rows if row.question_id is not None and (row.question or "").strip()}
                texts = {row.answer_id: _masked(row.question, student_format) for row in rows if row.answer_id in usable}
                with metered(scope):
                    vectors, rejected = await self._embed(institution_id, bot_id, texts)
                unusable = {row.answer_id for row in rows if row.answer_id not in usable} | rejected
                placed, handled = await self._store(institution_id, rows, vectors, unusable, now)
                added += placed
                # Go on only while every answer was stored and more may wait; one held back
                # (budget, outage, a failed write) would only be read, and paid for, again.
                if len(rows) < self._batch or handled < len(rows):
                    break
        return added

    async def _embed(
        self, institution_id: uuid.UUID, bot_id: uuid.UUID, texts: dict[uuid.UUID, str]
    ) -> tuple[dict[uuid.UUID, Sequence[float]], set[uuid.UUID]]:
        """Vectors, and the answers whose question the provider rejects. The questions go in calls
        within the provider's per-call limits (count and tokens, as for ingestion). A budget too
        small for a call, or a rejected question in it, sends that call's questions one by one. A
        refused budget, a rate limit or an outage ends the bot's turn: no burst on a provider that
        is already throttling. A question counts as rejected only if the provider is shown to
        work (another question, or a fixed probe text, goes through): an unknown model is a bad
        request too, and then every question waits."""
        vectors: dict[uuid.UUID, Sequence[float]] = {}
        refused: set[uuid.UUID] = set()
        for chunk in self._calls(texts):
            got, bad, stop = await self._embed_call(institution_id, bot_id, chunk, texts)
            vectors |= got
            refused |= bad
            if stop:
                break
        if refused and not vectors and not await self._provider_works():
            logger.warning("knowledge_gap_all_rejected institution_id=%s bot_id=%s", institution_id, bot_id)
            return {}, set()
        return vectors, refused

    def _calls(self, texts: dict[uuid.UUID, str]) -> list[list[uuid.UUID]]:
        calls: list[list[uuid.UUID]] = []
        current: list[uuid.UUID] = []
        tokens = 0
        for answer_id, question in texts.items():
            cost = max(1, count_tokens(question))
            if current and (len(current) >= self._batch or tokens + cost > self._call_tokens):
                calls.append(current)
                current, tokens = [], 0
            current.append(answer_id)
            tokens += cost
        if current:
            calls.append(current)
        return calls

    async def _embed_call(
        self, institution_id: uuid.UUID, bot_id: uuid.UUID, ids: list[uuid.UUID], texts: dict[uuid.UUID, str]
    ) -> tuple[dict[uuid.UUID, Sequence[float]], set[uuid.UUID], bool]:
        """(vectors, rejected, stop the bot's turn)."""
        try:
            embedded = await self._embedding.embed([texts[i] for i in ids], EmbeddingTask.QUERY)
            return dict(zip(ids, embedded, strict=True)), set(), False
        except (QuotaExhausted, ProviderError) as error:
            if len(ids) == 1 and _rejected(error):
                return {}, set(ids), False
            if len(ids) == 1 or not (_budget(error) or _rejected(error)):
                logger.warning("knowledge_gap_embedding_failed institution_id=%s bot_id=%s kind=%s", institution_id, bot_id, _kind(error))
                return {}, set(), True
        vectors: dict[uuid.UUID, Sequence[float]] = {}
        refused: set[uuid.UUID] = set()
        for answer_id in ids:
            try:
                vectors[answer_id] = (await self._embedding.embed([texts[answer_id]], EmbeddingTask.QUERY))[0]
            except (QuotaExhausted, ProviderError) as error:
                if _rejected(error):
                    refused.add(answer_id)
                    continue
                logger.warning("knowledge_gap_embedding_failed institution_id=%s bot_id=%s kind=%s", institution_id, bot_id, _kind(error))
                return vectors, refused, True
        return vectors, refused, False

    async def _provider_works(self) -> bool:
        """One call with a fixed text (no user data): does the provider embed at all?"""
        try:
            await self._embedding.embed([PROBE_TEXT], EmbeddingTask.QUERY)
        except (QuotaExhausted, ProviderError):
            return False
        return True

    async def _store(
        self,
        institution_id: uuid.UUID,
        rows: Sequence[Any],
        vectors: dict[uuid.UUID, Sequence[float]],
        unusable: set[uuid.UUID],
        now: datetime,
    ) -> tuple[int, int]:
        """Returns (members placed in a gap, answers stored at all). Places each answer in its own short transaction, holding at most one gap lock. It waits
        for a lock no longer than `PLACE_LOCK_TIMEOUT`, well under Postgres's deadlock check (1 s):
        against an asker deleting their conversation (messages, then the gap) the pass always
        gives way, and the answer waits for the next pass. Any database error drops that answer
        alone, never the batch (whose embeddings are already paid for)."""
        model = self._embedding.model_id
        added = handled = 0
        for row in rows:
            vector = vectors.get(row.answer_id)
            if vector is None and row.answer_id not in unusable:
                continue  # waits for the next pass (budget, outage)
            try:
                async with tenant_session(self._db, institution_id) as s:
                    # One clustering pass per institution at a time (several workers may run the loop).
                    await s.execute(
                        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"knowledge_gaps:{institution_id}"}
                    )
                    await s.execute(
                        text("SELECT set_config('lock_timeout', :ms, true)"), {"ms": f"{PLACE_LOCK_TIMEOUT_MS}ms"}
                    )
                    if vector is None:
                        await self._mark(s, institution_id, row)
                        placed = 0
                    else:
                        placed = await self._place(s, institution_id, row, [float(x) for x in vector], model, now)
                added += placed
                handled += 1
            except DBAPIError as error:
                logger.info("knowledge_gap_place_skipped institution_id=%s error=%s", institution_id, type(error.orig).__name__)
        return added, handled

    async def _mark(self, s, institution_id: uuid.UUID, row: Any) -> None:
        """Looked at, cannot be clustered: no pass picks it up again."""
        await s.execute(
            pg_insert(KnowledgeGapMember)
            .values(
                answer_message_id=row.answer_id,
                question_message_id=None,
                gap_id=None,
                institution_id=institution_id,
                bot_id=row.bot_id,
                created_at=row.created_at,
            )
            .on_conflict_do_nothing(index_elements=["answer_message_id"])
        )

    async def _place(self, s, institution_id: uuid.UUID, row: Any, values: list[float], model: str, now: datetime) -> int:
        # Single link: the open gap holding the nearest member of a live conversation (an expired
        # one attracts nothing). The gap is locked: the trigger that drops an emptied gap waits for
        # this pass and then sees the member placed here.
        live = _live_members(institution_id, now).subquery()
        distance = live.c.embedding.cosine_distance(values)
        nearest = (
            await s.execute(
                select(KnowledgeGap.id, distance.label("distance"))
                .join(live, live.c.gap_id == KnowledgeGap.id)
                .where(
                    KnowledgeGap.institution_id == institution_id,
                    KnowledgeGap.bot_id == row.bot_id,
                    KnowledgeGap.status == "open",
                    KnowledgeGap.embedding_model == model,
                )
                .order_by(distance, KnowledgeGap.id)
                .limit(1)
                .with_for_update(of=KnowledgeGap)
            )
        ).one_or_none()
        if nearest is not None and nearest.distance <= MAX_DISTANCE:
            gap_id = nearest.id
        else:
            gap_id = uuid7()
            await s.execute(
                pg_insert(KnowledgeGap).values(
                    id=gap_id,
                    public_id=public_id("gap"),
                    institution_id=institution_id,
                    bot_id=row.bot_id,
                    embedding_model=model,
                )
            )
        inserted = await s.execute(
            pg_insert(KnowledgeGapMember)
            .values(
                answer_message_id=row.answer_id,
                question_message_id=row.question_id,
                gap_id=gap_id,
                institution_id=institution_id,
                bot_id=row.bot_id,
                embedding=values,
                created_at=row.created_at,
            )
            .on_conflict_do_nothing(index_elements=["answer_message_id"])
        )
        if not inserted.rowcount and (nearest is None or nearest.distance > MAX_DISTANCE):
            # Placed by another pass meanwhile: the gap opened for it stays empty, so it goes.
            await s.execute(delete(KnowledgeGap).where(KnowledgeGap.id == gap_id, KnowledgeGap.institution_id == institution_id))
        return inserted.rowcount or 0


async def cluster_loop(clusterer: GapClusterer, *, every: timedelta = CLUSTER_EVERY) -> None:
    while True:
        try:
            await clusterer.run_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("knowledge_gap_loop_failed")
        await asyncio.sleep(every.total_seconds())


# --- the panel ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class GapView:
    public_id: str
    bot_public_id: str
    bot_name: str
    status: str
    count: int
    first_seen_at: datetime
    last_seen_at: datetime
    questions: list[str]
    resolved_at: datetime | None
    resolved_by: str | None
    note_document_public_id: str | None
    note_title: str | None


@dataclass(frozen=True)
class GapResolution:
    gap_public_id: str
    note: SourceCreated


def _live_members(institution_id: uuid.UUID, now: datetime):
    """Members whose conversation has not expired and whose answer is still unanswered."""
    answer = aliased(Message)
    return (
        select(KnowledgeGapMember)
        .join(
            answer,
            and_(answer.id == KnowledgeGapMember.answer_message_id, answer.institution_id == KnowledgeGapMember.institution_id),
        )
        .join(
            Conversation,
            and_(Conversation.id == answer.conversation_id, Conversation.institution_id == answer.institution_id),
        )
        .where(
            KnowledgeGapMember.institution_id == institution_id,
            Conversation.expires_at > now,
            # Still unanswered: refused, or rated down now (a thumbs-down taken back leaves it).
            or_(
                answer.refusal_reason.in_(GAP_REFUSAL_REASONS),
                exists().where(Feedback.message_id == answer.id, Feedback.rating == "down"),
            ),
        )
    )


class GapBrowser:
    def __init__(self, db: Database, sources: SourceService, clock: Clock) -> None:
        self._db = db
        self._sources = sources
        self._clock = clock

    async def list(
        self, ctx: TenantPrincipal, *, status: str = "open", bot_public_id: str | None = None, limit: int = 50
    ) -> list[GapView]:
        if status not in STATUSES:
            raise ProblemError(400, "invalid_request")
        if bot_public_id is not None and not is_public_id(bot_public_id, "bot"):
            raise ProblemError(400, "invalid_request")
        now = self._clock()
        live = _live_members(ctx.institution_id, now).subquery()
        counts = (
            select(
                live.c.gap_id,
                func.count().label("n"),
                func.min(live.c.created_at).label("first_seen"),
                func.max(live.c.created_at).label("last_seen"),
            )
            .group_by(live.c.gap_id)
            .subquery()
        )
        query = (
            select(
                KnowledgeGap.id,
                KnowledgeGap.public_id,
                KnowledgeGap.status,
                KnowledgeGap.resolved_at,
                KnowledgeGap.resolved_by,
                Bot.public_id.label("bot_public_id"),
                Bot.name.label("bot_name"),
                counts.c.n,
                counts.c.first_seen,
                counts.c.last_seen,
                Document.public_id.label("note_public_id"),
                Document.title.label("note_title"),
            )
            .join(counts, counts.c.gap_id == KnowledgeGap.id)
            .join(Bot, and_(Bot.id == KnowledgeGap.bot_id, Bot.institution_id == KnowledgeGap.institution_id))
            .outerjoin(
                Document,
                and_(Document.id == KnowledgeGap.resolved_document_id, Document.institution_id == KnowledgeGap.institution_id),
            )
            .where(KnowledgeGap.institution_id == ctx.institution_id, KnowledgeGap.status == status)
        )
        if bot_public_id is not None:
            query = query.where(Bot.public_id == bot_public_id)
        if status == "open":
            query = query.order_by(counts.c.n.desc(), counts.c.last_seen.desc(), KnowledgeGap.id)
        else:
            query = query.order_by(KnowledgeGap.resolved_at.desc(), KnowledgeGap.id)
        query = query.limit(max(1, min(limit, MAX_GAPS_LISTED)))
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            student_format = parse_student_format(
                (
                    await s.execute(select(Institution.student_number_format).where(Institution.id == ctx.institution_id))
                ).scalar_one_or_none()
            )
            rows = (await s.execute(query)).all()
            questions = await self._questions(s, ctx.institution_id, now, [row.id for row in rows])
        return [
            GapView(
                public_id=row.public_id,
                bot_public_id=row.bot_public_id,
                bot_name=row.bot_name,
                status=row.status,
                count=int(row.n),
                first_seen_at=row.first_seen,
                last_seen_at=row.last_seen,
                questions=_distinct([_masked(t, student_format, QUESTION_CHARS) for t in questions.get(row.id, [])]),
                resolved_at=row.resolved_at,
                resolved_by=row.resolved_by,
                note_document_public_id=row.note_public_id,
                note_title=row.note_title,
            )
            for row in rows
        ]

    async def _questions(self, s, institution_id: uuid.UUID, now: datetime, gap_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
        """The latest questions of each gap (a few more than shown: repeats are dropped)."""
        if not gap_ids:
            return {}
        live = _live_members(institution_id, now).where(KnowledgeGapMember.gap_id.in_(gap_ids)).subquery()
        asked = aliased(Message)
        rank = func.row_number().over(
            partition_by=live.c.gap_id, order_by=(live.c.created_at.desc(), live.c.answer_message_id.desc())
        )
        ranked = (
            select(live.c.gap_id, asked.text_masked, rank.label("rank"))
            .join(asked, and_(asked.id == live.c.question_message_id, asked.institution_id == live.c.institution_id))
            .subquery()
        )
        found: dict[uuid.UUID, list[str]] = defaultdict(list)
        for row in (
            await s.execute(
                select(ranked.c.gap_id, ranked.c.text_masked)
                .where(ranked.c.rank <= QUESTIONS_PER_GAP * 3)
                .order_by(ranked.c.gap_id, ranked.c.rank)
            )
        ).all():
            found[row.gap_id].append(row.text_masked)
        return found

    async def resolve(
        self, ctx: TenantPrincipal, gap_public_id: str, *, title: str, body_markdown: str, ip_hash: str | None
    ) -> GapResolution:
        """Writes the note on the gap's bot (every check of a note applies) and closes the gap in the
        same transaction, with its audit entry: either all of it commits or none of it. A second
        editor's close finds the gap closed (409) and takes its own note back with it."""
        if not is_public_id(gap_public_id, "gap"):
            raise _not_found()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            gap = (
                await s.execute(
                    select(KnowledgeGap.id, KnowledgeGap.status, Bot.public_id.label("bot_public_id"))
                    .join(Bot, and_(Bot.id == KnowledgeGap.bot_id, Bot.institution_id == KnowledgeGap.institution_id))
                    .where(KnowledgeGap.public_id == gap_public_id, KnowledgeGap.institution_id == ctx.institution_id)
                )
            ).one_or_none()
        if gap is None:
            raise _not_found()
        if gap.status != "open":
            raise ProblemError(409, "gap_resolved")

        async def close(s: AsyncSession, document_id: uuid.UUID, document_public_id: str) -> None:
            closed = (
                await s.execute(
                    update(KnowledgeGap)
                    .where(
                        KnowledgeGap.id == gap.id,
                        KnowledgeGap.institution_id == ctx.institution_id,
                        KnowledgeGap.status == "open",
                    )
                    .values(
                        status="resolved",
                        resolved_by=ctx.user_public_id,
                        resolved_at=self._clock(),
                        resolved_document_id=document_id,
                    )
                    .returning(KnowledgeGap.id)
                )
            ).scalar_one_or_none()
            if closed is None:
                still = await s.scalar(select(KnowledgeGap.id).where(KnowledgeGap.id == gap.id))
                raise ProblemError(409, "gap_resolved") if still is not None else _not_found()
            await audit_record(
                s,
                institution_id=ctx.institution_id,
                actor_type="user",
                actor_id=ctx.user_public_id,
                action="knowledge_gap.resolved",
                target=gap_public_id,
                metadata={"bot": gap.bot_public_id, "document": document_public_id},
                ip_hash=ip_hash,
            )

        note = await self._sources.create_note(
            ctx, gap.bot_public_id, title=title, body_markdown=body_markdown, pinned=False, ip_hash=ip_hash, within=close
        )
        return GapResolution(gap_public_id, note)


def _budget(error: BaseException) -> bool:
    """A refused budget (not an unreachable ledger, which is an outage)."""
    if isinstance(error, QuotaExhausted):
        return True
    return isinstance(error, ProviderError) and error.kind == ProviderErrorKind.QUOTA and not isinstance(error, LedgerUnavailable)


def _rejected(error: BaseException) -> bool:
    return isinstance(error, ProviderError) and error.kind == ProviderErrorKind.BAD_REQUEST


def _kind(error: BaseException) -> str:
    return error.kind.value if isinstance(error, ProviderError) else "quota"


def _distinct(questions: list[str]) -> list[str]:
    seen: set[str] = set()
    kept: list[str] = []
    for q in questions:
        key = q.casefold()
        if key in seen:
            continue
        seen.add(key)
        kept.append(q)
        if len(kept) == QUESTIONS_PER_GAP:
            break
    return kept
