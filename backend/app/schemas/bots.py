"""Bot response models, shared by the panel and the platform support routers."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.services.content.bots import BotView, StatusChangeView


class BotSettingsOut(BaseModel):
    announcement_ttl_days: int
    contact_info: str
    top_k: int | None  # None: the platform default


class BotOut(BaseModel):
    id: str
    name: str
    slug: str
    description: str
    topic_profile: str
    sample_questions: list[str]
    languages: list[str]
    status: Literal["draft", "published", "paused"]
    content_version: int
    published_version: int | None
    settings: BotSettingsOut
    created_at: datetime
    updated_at: datetime


class BotsOut(BaseModel):
    items: list[BotOut]
    next_cursor: str | None


def bot_out(view: BotView) -> BotOut:
    return BotOut(
        id=view.public_id,
        name=view.name,
        slug=view.slug,
        description=view.description,
        topic_profile=view.topic_profile,
        sample_questions=view.sample_questions,
        languages=view.languages,
        status=view.status,  # type: ignore[arg-type]
        content_version=view.content_version,
        published_version=view.published_version,
        settings=BotSettingsOut(
            announcement_ttl_days=view.settings.announcement_ttl_days,
            contact_info=view.settings.contact_info,
            top_k=view.settings.top_k,
        ),
        created_at=view.created_at,
        updated_at=view.updated_at,
    )


class StatusChangeOut(BaseModel):
    status: Literal["published", "paused"]
    reason: str | None
    content_version: int
    actor_id: str
    created_at: datetime
    gate: Literal["passed", "overridden"] | None = None


class StatusChangesOut(BaseModel):
    items: list[StatusChangeOut]


def status_changes_out(views: list[StatusChangeView]) -> StatusChangesOut:
    return StatusChangesOut(
        items=[
            StatusChangeOut(
                status=v.status,  # type: ignore[arg-type]
                reason=v.reason,
                content_version=v.content_version,
                actor_id=v.actor_id,
                created_at=v.created_at,
                gate=v.gate,  # type: ignore[arg-type]
            )
            for v in views
        ]
    )
