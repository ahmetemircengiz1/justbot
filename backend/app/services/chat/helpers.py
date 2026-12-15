"""The chat's helper calls (Spec 05 section 3, #96): feedback on an answer, the asker deleting
a conversation of their own, and a citation's detail.

Each call is authenticated like a question (the session token, re-checked against the database,
from the chat origin only) and counted by the request tiers before any lookup (SEC-062). Only the
session's own rows are reachable: a conversation of another subject, widget or institution, an
expired one, or an unknown id are all the same 404 (SEC-002).
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, replace
from typing import Any, Literal

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects.postgresql import insert

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import is_public_id
from app.models import Institution
from app.models.chat import FEEDBACK_REASONS, MAX_FEEDBACK_COMMENT_CHARS, Conversation, Feedback, Message
from app.services.chat.service import parse_student_format
from app.services.limits.tiers import RateSettings, RequestScope, TieredLimiter, check_rate
from app.services.privacy import pii
from app.services.rag.resilience import ConversationLock
from app.services.widgets.sessions import SessionClaims, WidgetSessionService

logger = logging.getLogger(__name__)

MAX_SOURCE_SNIPPET_CHARS = 1000  # Spec 05 section 3
HELPER_RATE_FACTOR = 3  # helper calls per minute per session: this many times the questions
CITATION_ID = re.compile(r"^(msg_[0-9A-Za-z]{22})\.([1-9][0-9]?)$")


@dataclass(frozen=True)
class FeedbackIn:
    message_id: str
    rating: Literal["up", "down"]
    reason_code: str | None = None
    comment: str | None = None


class ChatHelpers:
    def __init__(
        self,
        db: Database,
        clock: Clock,
        sessions: WidgetSessionService,
        limiter: TieredLimiter,
        rates: RateSettings,
        lock: ConversationLock,
    ) -> None:
        self._lock = lock
        self._db = db
        self._clock = clock
        self._sessions = sessions
        self._limiter = limiter
        self._rates = rates

    async def _gate(self, token: str | None, request_origin: str | None, ip: str | None) -> SessionClaims:
        self._sessions.require_chat_origin(request_origin)
        claims = await self._sessions.authenticate(token)
        if not ip:
            logger.error("chat_without_client_ip")
            raise ProblemError(503, "service_degraded")
        # Their own session, widget and IP buckets (opening citations costs no question), each
        # with room for several calls per answer. Only the institution and global ceilings, far
        # above any one widget, are shared with the questions.
        rates = self._rates
        await check_rate(
            self._limiter,
            RequestScope(
                ip=ip,
                institution_id=str(claims.institution_id),
                widget_id=f"helpers:{claims.widget_id}",
                session_id=f"helpers:{claims.subject_hex}",
                ip_bucket="helpers:",
            ),
            replace(
                rates,
                session_per_minute=rates.session_per_minute * HELPER_RATE_FACTOR,
                widget_per_minute=rates.widget_per_minute * HELPER_RATE_FACTOR,
                ip_per_minute=rates.ip_per_minute * HELPER_RATE_FACTOR,
            ),
        )
        return claims

    @staticmethod
    def _mine(claims: SessionClaims):
        """The session's own conversations."""
        return (
            Conversation.institution_id == claims.institution_id,
            Conversation.widget_id == claims.widget_id,
            Conversation.anon_subject_hash == claims.subject_hex,
        )

    def _own(self, claims: SessionClaims):
        """The session's own conversations that have not expired (what may still be read)."""
        return (*self._mine(claims), Conversation.expires_at > self._clock())

    async def _answer(self, s, claims: SessionClaims, message_public: str):
        if not is_public_id(message_public, "msg"):
            raise ProblemError(404, "not_found")
        row = (
            await s.execute(
                select(Message.id, Message.bot_id, Message.citations)
                .join(
                    Conversation,
                    (Conversation.id == Message.conversation_id) & (Conversation.institution_id == Message.institution_id),
                )
                .where(
                    Message.public_id == message_public,
                    Message.institution_id == claims.institution_id,
                    Message.role == "assistant",
                    *self._own(claims),
                )
            )
        ).one_or_none()
        if row is None:
            raise ProblemError(404, "not_found")
        return row

    # --- feedback (RAG-140) --------------------------------------------------------------------

    async def feedback(
        self, token: str | None, *, request_origin: str | None, ip: str | None, body: FeedbackIn
    ) -> None:
        claims = await self._gate(token, request_origin, ip)
        if body.rating == "up" and (body.reason_code is not None or body.comment):
            raise ProblemError(400, "invalid_request")  # a reason and a comment go with a down only
        if body.reason_code is not None and body.reason_code not in FEEDBACK_REASONS:
            raise ProblemError(400, "invalid_request")
        async with tenant_session(self._db, claims.institution_id) as s:
            answer = await self._answer(s, claims, body.message_id)
            comment = None
            if body.comment and body.comment.strip():
                spec = (
                    await s.execute(
                        select(Institution.student_number_format).where(Institution.id == claims.institution_id)
                    )
                ).scalar_one_or_none()
                # Masked before it is stored (ARC-031); cut after masking, at the column's limit.
                comment = pii.mask(body.comment, student_format=parse_student_format(spec)).text[:MAX_FEEDBACK_COMMENT_CHARS]
            now = self._clock()
            values: dict[str, Any] = {
                "rating": body.rating,
                "reason_code": body.reason_code,
                "comment_masked": comment,
                "updated_at": now,
            }
            # One rating per answer; asking again changes it. A deletion of the conversation that
            # commits in between leaves the insert without its message: the same 404.
            try:
                await s.execute(
                    insert(Feedback)
                    .values(
                        message_id=answer.id,
                        institution_id=claims.institution_id,
                        bot_id=answer.bot_id,
                        created_at=now,
                        **values,
                    )
                    .on_conflict_do_update(index_elements=[Feedback.message_id], set_=values)
                )
            except IntegrityError as error:
                if _sqlstate(error) != FOREIGN_KEY_VIOLATION:
                    raise
                raise ProblemError(404, "not_found") from None
        logger.info("chat_feedback rating=%s reason=%s", body.rating, body.reason_code or "-")

    # --- the asker's own deletion (Spec 05 section 3) -------------------------------------------

    async def delete_conversation(
        self, token: str | None, *, request_origin: str | None, ip: str | None, conversation_id: str
    ) -> None:
        claims = await self._gate(token, request_origin, ip)
        if not is_public_id(conversation_id, "cnv"):
            raise ProblemError(404, "not_found")
        # Expired ones too: their rows stay until the purge, and the asker's deletion still holds.
        async with tenant_session(self._db, claims.institution_id) as s:
            found = (
                await s.execute(
                    select(Conversation.id).where(Conversation.public_id == conversation_id, *self._mine(claims))
                )
            ).scalar_one_or_none()
        if found is None:
            raise ProblemError(404, "not_found")
        # Under the conversation's lock: while an answer still streams, 409 (ConversationBusy),
        # so the answer is stored whole before its conversation can go.
        async with self._lock.hold(found):
            async with tenant_session(self._db, claims.institution_id) as s:
                # Its messages, their traces and feedback go by cascade (migration 019).
                gone = (
                    await s.execute(
                        delete(Conversation).where(Conversation.id == found, *self._mine(claims)).returning(Conversation.id)
                    )
                ).scalar_one_or_none()
        if gone is None:
            raise ProblemError(404, "not_found")
        logger.info("chat_conversation_deleted")

    # --- a citation's detail -------------------------------------------------------------------

    async def source(
        self, token: str | None, *, request_origin: str | None, ip: str | None, citation: str
    ) -> dict[str, Any]:
        claims = await self._gate(token, request_origin, ip)
        match = CITATION_ID.fullmatch(citation)
        if match is None:
            raise ProblemError(404, "not_found")
        message_public, n = match.group(1), int(match.group(2))
        async with tenant_session(self._db, claims.institution_id) as s:
            answer = await self._answer(s, claims, message_public)
        citations = answer.citations if isinstance(answer.citations, list) else []
        if n > len(citations) or not isinstance(citations[n - 1], dict):
            raise ProblemError(404, "not_found")
        stored = citations[n - 1]  # as stored: masked like the answer (#95)
        snippet = stored.get("snippet")
        return {
            "id": citation,
            "title": _text(stored.get("title")),
            "article_no": _text(stored.get("article_no")),
            "page": stored.get("page") if isinstance(stored.get("page"), int) else None,
            "date": _text(stored.get("date")),
            "url": _text(stored.get("url")),
            "snippet": snippet[:MAX_SOURCE_SNIPPET_CHARS] if isinstance(snippet, str) else None,
        }


FOREIGN_KEY_VIOLATION = "23503"


def _sqlstate(error: IntegrityError) -> str | None:
    orig = error.orig
    return getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None

