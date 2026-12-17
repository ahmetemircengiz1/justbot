"""Panel conversation responses (Spec 05 section 6.1, issue #111). Masked text only; no subject
hash, no internal id."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from app.services.chat.conversations import ConversationDetail, ConversationSummary, MessageView


class ConversationOut(BaseModel):
    conversation_id: str
    bot_id: str
    bot_name: str
    widget_id: str | None
    channel: str
    language: str
    started_at: datetime
    last_activity_at: datetime
    message_count: int
    thumbs_down_count: int
    refusal_count: int
    preview: str


class ConversationsOut(BaseModel):
    items: list[ConversationOut]
    next_cursor: str | None


class CitationOut(BaseModel):
    n: int
    title: str | None
    article_no: str | None
    page: int | None
    url: str | None


class FeedbackOut(BaseModel):
    rating: str
    reason_code: str | None
    comment: str | None


class MessageOut(BaseModel):
    message_id: str
    role: str
    text: str
    refusal_reason: str | None
    created_at: datetime
    citations: list[CitationOut]
    feedback: FeedbackOut | None


class ConversationDetailOut(BaseModel):
    conversation: ConversationOut
    messages: list[MessageOut]
    next_cursor: str | None


def conversation_out(v: ConversationSummary) -> ConversationOut:
    return ConversationOut(
        conversation_id=v.public_id,
        bot_id=v.bot_public_id,
        bot_name=v.bot_name,
        widget_id=v.widget_public_id,
        channel=v.channel,
        language=v.language,
        started_at=v.started_at,
        last_activity_at=v.last_activity_at,
        message_count=v.message_count,
        thumbs_down_count=v.thumbs_down_count,
        refusal_count=v.refusal_count,
        preview=v.preview,
    )


def _message_out(m: MessageView) -> MessageOut:
    return MessageOut(
        message_id=m.public_id,
        role=m.role,
        text=m.text,
        refusal_reason=m.refusal_reason,
        created_at=m.created_at,
        citations=[CitationOut(n=c.n, title=c.title, article_no=c.article_no, page=c.page, url=c.url) for c in m.citations],
        feedback=FeedbackOut(rating=m.feedback.rating, reason_code=m.feedback.reason_code, comment=m.feedback.comment)
        if m.feedback is not None
        else None,
    )


def detail_out(d: ConversationDetail) -> ConversationDetailOut:
    return ConversationDetailOut(
        conversation=conversation_out(d.conversation),
        messages=[_message_out(m) for m in d.messages],
        next_cursor=d.next_cursor,
    )
