"""The panel's conversation browser (Spec 05 section 6.1, issue #111): every member reads the
institution's conversations, masked, with the thumbs-down and refusal filters.

Only masked text is stored (SEC-031). Every text is masked again on the way out with the
institution's current student number format: a row kept before that format was set, or by an
older masker, never reaches the panel unmasked. Masking is idempotent, so a masked row is
returned as stored.

Expired conversations (past `expires_at`, waiting for the retention purge) are not shown. The
end user's subject hash never leaves the server.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, exists, func, select
from sqlalchemy.orm import aliased

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import is_public_id
from app.models import Bot, Institution, Widget
from app.models.chat import Conversation, Feedback, Message
from app.security.cursor import CursorCodec, Position
from app.services.chat.service import parse_student_format
from app.services.identity.members import Page, TenantPrincipal, _paged
from app.services.privacy import pii

PREVIEW_CHARS = 160
# An interrupted answer (the asker left, the time limit or an outage) is no refusal by the bot.
NOT_A_REFUSAL = "interrupted"


@dataclass(frozen=True)
class ConversationFilters:
    bot_public_id: str | None = None
    thumbs_down: bool = False
    refused: bool = False
    newest: bool = False

    def list_name(self, institution_public_id: str) -> str:
        # The cursor is bound to the filters and the order: it cannot be replayed under others.
        return "/".join(
            (
                "conversations",
                institution_public_id,
                self.bot_public_id or "-",
                "down" if self.thumbs_down else "-",
                "refused" if self.refused else "-",
                "newest" if self.newest else "oldest",
            )
        )


@dataclass(frozen=True)
class ConversationSummary:
    public_id: str
    bot_public_id: str
    bot_name: str
    widget_public_id: str | None
    channel: str
    language: str
    started_at: datetime
    last_activity_at: datetime
    message_count: int
    thumbs_down_count: int
    refusal_count: int
    preview: str


@dataclass(frozen=True)
class CitationView:
    n: int
    title: str | None
    article_no: str | None
    page: int | None
    url: str | None


@dataclass(frozen=True)
class FeedbackView:
    rating: str
    reason_code: str | None
    comment: str | None


@dataclass(frozen=True)
class MessageView:
    public_id: str
    role: str
    text: str
    refusal_reason: str | None
    created_at: datetime
    citations: list[CitationView]
    feedback: FeedbackView | None


@dataclass(frozen=True)
class ConversationDetail:
    conversation: ConversationSummary
    messages: list[MessageView]
    next_cursor: str | None


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


def _web_address(value: Any) -> str | None:
    """Only an http(s) address is offered as a link: a stored `javascript:` never is."""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    lowered = value.lower()
    return value if lowered.startswith("https://") or lowered.startswith("http://") else None


def _page_number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class _Masker:
    def __init__(self, student_format: re.Pattern[str] | None) -> None:
        self._format = student_format

    def text(self, value: str) -> str:
        return pii.mask(value, student_format=self._format).text

    def optional(self, value: Any) -> str | None:
        return self.text(value) if isinstance(value, str) else None

    def preview(self, value: str | None) -> str:
        if not value:
            return ""
        # Masked whole, then cut: a cut first could leave half an address the masker misses.
        points = list(self.text(value))
        return "".join(points[:PREVIEW_CHARS]) + ("…" if len(points) > PREVIEW_CHARS else "")


def _counts():
    """Per conversation: its messages, its thumbs-down answers and the bot's refusals."""
    messages = (
        select(func.count())
        .where(Message.conversation_id == Conversation.id, Message.institution_id == Conversation.institution_id)
        .scalar_subquery()
    )
    down = (
        select(func.count())
        .select_from(Feedback)
        .join(Message, and_(Message.id == Feedback.message_id, Message.institution_id == Feedback.institution_id))
        .where(
            Message.conversation_id == Conversation.id,
            Message.institution_id == Conversation.institution_id,
            Feedback.rating == "down",
        )
        .scalar_subquery()
    )
    refusals = (
        select(func.count())
        .where(
            Message.conversation_id == Conversation.id,
            Message.institution_id == Conversation.institution_id,
            Message.refusal_reason.is_not(None),
            Message.refusal_reason != NOT_A_REFUSAL,
        )
        .scalar_subquery()
    )
    first = aliased(Message)
    preview = (
        select(first.text_masked)
        .where(
            first.conversation_id == Conversation.id,
            first.institution_id == Conversation.institution_id,
            first.role == "user",
        )
        .order_by(first.created_at, first.id)
        .limit(1)
        .scalar_subquery()
    )
    return messages, down, refusals, preview


def _summary_query(institution_id: uuid.UUID, now: datetime):
    messages, down, refusals, preview = _counts()
    return (
        select(
            Conversation.id,
            Conversation.public_id,
            Conversation.channel,
            Conversation.language,
            Conversation.started_at,
            Conversation.last_activity_at,
            Bot.public_id.label("bot_public_id"),
            Bot.name.label("bot_name"),
            Widget.public_id.label("widget_public_id"),
            messages.label("message_count"),
            down.label("thumbs_down_count"),
            refusals.label("refusal_count"),
            preview.label("preview"),
        )
        .join(Bot, and_(Bot.id == Conversation.bot_id, Bot.institution_id == Conversation.institution_id))
        .outerjoin(
            Widget, and_(Widget.id == Conversation.widget_id, Widget.institution_id == Conversation.institution_id)
        )
        .where(Conversation.institution_id == institution_id, Conversation.expires_at > now)
    )


def _summary(row: Any, masker: _Masker) -> ConversationSummary:
    return ConversationSummary(
        public_id=row.public_id,
        bot_public_id=row.bot_public_id,
        bot_name=row.bot_name,
        widget_public_id=row.widget_public_id,
        channel=row.channel,
        language=row.language,
        started_at=row.started_at,
        last_activity_at=row.last_activity_at,
        message_count=int(row.message_count or 0),
        thumbs_down_count=int(row.thumbs_down_count or 0),
        refusal_count=int(row.refusal_count or 0),
        preview=masker.preview(row.preview),
    )


def _citations(raw: Any, masker: _Masker) -> list[CitationView]:
    if not isinstance(raw, list):
        return []
    # A stored entry that is not an object (old or corrupt) is skipped, not fatal.
    entries = (c for c in raw if isinstance(c, Mapping))
    return [
        CitationView(
            n=n,
            title=masker.optional(c.get("title")),
            article_no=masker.optional(c.get("article_no")),
            page=_page_number(c.get("page")),
            url=_web_address(c.get("url")),
        )
        for n, c in enumerate(entries, 1)
    ]


class ConversationBrowser:
    def __init__(self, db: Database, cursors: CursorCodec, clock: Clock) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock

    def _after(self, name: str, cursor: str | None) -> Position | None:
        if cursor is None:
            return None
        after = self._cursors.decode(name, cursor)
        if after is None:
            raise _invalid()
        return after

    async def _masker(self, s, institution_id: uuid.UUID) -> _Masker:
        spec = await s.scalar(select(Institution.student_number_format).where(Institution.id == institution_id))
        return _Masker(parse_student_format(spec))

    async def list(
        self, ctx: TenantPrincipal, filters: ConversationFilters, *, limit: int, cursor: str | None
    ) -> Page[ConversationSummary]:
        name = filters.list_name(ctx.institution_public_id)
        after = self._after(name, cursor)
        query = _summary_query(ctx.institution_id, self._clock())
        if filters.thumbs_down:
            query = query.where(
                exists(
                    select(Feedback.message_id)
                    .join(Message, and_(Message.id == Feedback.message_id, Message.institution_id == Feedback.institution_id))
                    .where(
                        Message.conversation_id == Conversation.id,
                        Message.institution_id == Conversation.institution_id,
                        Feedback.rating == "down",
                    )
                )
            )
        if filters.refused:
            query = query.where(
                exists(
                    select(Message.id).where(
                        Message.conversation_id == Conversation.id,
                        Message.institution_id == Conversation.institution_id,
                        Message.refusal_reason.is_not(None),
                        Message.refusal_reason != NOT_A_REFUSAL,
                    )
                )
            )
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            if filters.bot_public_id is not None:
                if not is_public_id(filters.bot_public_id, "bot"):
                    raise _not_found()
                bot_id = await s.scalar(
                    select(Bot.id).where(Bot.institution_id == ctx.institution_id, Bot.public_id == filters.bot_public_id)
                )
                if bot_id is None:
                    raise _not_found()
                query = query.where(Conversation.bot_id == bot_id)
            rows = (
                await s.execute(
                    _paged(query, Conversation.started_at, Conversation.id, after, limit, newest=filters.newest)
                )
            ).all()
            masker = await self._masker(s, ctx.institution_id)
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            next_cursor = self._cursors.encode(name, Position(items[-1].started_at, items[-1].id))
        return Page([_summary(r, masker) for r in items], next_cursor)

    async def get(
        self, ctx: TenantPrincipal, conversation_public_id: str, *, limit: int, cursor: str | None
    ) -> ConversationDetail:
        if not is_public_id(conversation_public_id, "cnv"):
            raise _not_found()
        name = f"conversation/{ctx.institution_public_id}/{conversation_public_id}"
        after = self._after(name, cursor)
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            head = (
                await s.execute(
                    _summary_query(ctx.institution_id, self._clock()).where(
                        Conversation.public_id == conversation_public_id
                    )
                )
            ).one_or_none()
            if head is None:
                raise _not_found()
            query = select(
                Message.id,
                Message.public_id,
                Message.role,
                Message.text_masked,
                Message.refusal_reason,
                Message.created_at,
                Message.citations,
                Feedback.rating,
                Feedback.reason_code,
                Feedback.comment_masked,
            ).outerjoin(
                Feedback, and_(Feedback.message_id == Message.id, Feedback.institution_id == Message.institution_id)
            ).where(Message.institution_id == ctx.institution_id, Message.conversation_id == head.id)
            rows = (await s.execute(_paged(query, Message.created_at, Message.id, after, limit))).all()
            masker = await self._masker(s, ctx.institution_id)
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            next_cursor = self._cursors.encode(name, Position(items[-1].created_at, items[-1].id))
        messages = [
            MessageView(
                public_id=r.public_id,
                role=r.role,
                text=masker.text(r.text_masked),
                refusal_reason=r.refusal_reason,
                created_at=r.created_at,
                citations=_citations(r.citations, masker) if r.role == "assistant" else [],
                feedback=FeedbackView(r.rating, r.reason_code, masker.optional(r.comment_masked))
                if r.rating is not None
                else None,
            )
            for r in items
        ]
        return ConversationDetail(_summary(head, masker), messages, next_cursor)
