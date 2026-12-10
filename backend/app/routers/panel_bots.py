"""Panel: an institution's bots (Spec 04 §7.4 role matrix, SEC-045, API-006, API-061).

Thin shell over `BotService`; authorization is the `require_role` dependency on
each route (roles read from the database), re-checked by the service on writes.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import AnyMember, Editor, OwnerRecentMfa
from app.services.content.bots import DEFAULT_ANNOUNCEMENT_TTL_DAYS, MAX_SAMPLE_QUESTIONS, BotChanges, BotView

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-bots"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 409: PROBLEM}
BotId = Annotated[str, Path(min_length=1, max_length=40)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]
Language = Literal["tr", "en"]
Name = Annotated[str, Field(min_length=1, max_length=120)]
Slug = Annotated[str, Field(min_length=1, max_length=63)]
Description = Annotated[str, Field(max_length=2000)]
TopicProfile = Annotated[str, Field(max_length=4000)]
Questions = Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=MAX_SAMPLE_QUESTIONS)]
Languages = Annotated[list[Language], Field(min_length=1, max_length=2)]
TtlDays = Annotated[int, Field(ge=1, le=3650)]
Contact = Annotated[str, Field(max_length=500)]


class BotSettingsOut(BaseModel):
    announcement_ttl_days: int
    contact_info: str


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


class BotSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    announcement_ttl_days: TtlDays | None = None
    contact_info: Contact | None = None


class BotIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    slug: Slug | None = None  # derived from the name when absent
    description: Description = ""
    topic_profile: TopicProfile = ""
    sample_questions: Questions = []
    languages: Languages = ["tr"]
    settings: BotSettingsIn = BotSettingsIn()


class BotPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    slug: Slug | None = None
    description: Description | None = None
    topic_profile: TopicProfile | None = None
    sample_questions: Questions | None = None
    languages: Languages | None = None
    settings: BotSettingsIn | None = None


class DeleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # API-061: the caller types the bot's name to confirm the deletion.
    confirm_name: Name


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
            announcement_ttl_days=view.settings.announcement_ttl_days, contact_info=view.settings.contact_info
        ),
        created_at=view.created_at,
        updated_at=view.updated_at,
    )


def _ip_hash(request: Request) -> str | None:
    return request.app.state.sessions.ip_key(client_ip(request))


@router.get("/{institution_id}/bots", responses=ERRORS)
async def list_bots(request: Request, ctx: AnyMember, limit: Limit = 50, cursor: Cursor = None) -> BotsOut:
    page = await request.app.state.bots.list(ctx, limit=limit, cursor=cursor)
    return BotsOut(items=[bot_out(b) for b in page.items], next_cursor=page.next_cursor)


@router.post("/{institution_id}/bots", status_code=201, responses=ERRORS)
async def create_bot(request: Request, body: BotIn, ctx: Editor) -> BotOut:
    view = await request.app.state.bots.create(
        ctx,
        name=body.name,
        slug=body.slug,
        description=body.description,
        topic_profile=body.topic_profile,
        sample_questions=body.sample_questions,
        languages=list(body.languages),
        announcement_ttl_days=body.settings.announcement_ttl_days or DEFAULT_ANNOUNCEMENT_TTL_DAYS,
        contact_info=body.settings.contact_info or "",
        ip_hash=_ip_hash(request),
    )
    return bot_out(view)


@router.get("/{institution_id}/bots/{bot_id}", responses=ERRORS)
async def get_bot(request: Request, bot_id: BotId, ctx: AnyMember) -> BotOut:
    return bot_out(await request.app.state.bots.get(ctx, bot_id))


@router.patch("/{institution_id}/bots/{bot_id}", responses=ERRORS)
async def update_bot(request: Request, bot_id: BotId, body: BotPatch, ctx: Editor) -> BotOut:
    settings = body.settings or BotSettingsIn()
    changes = BotChanges(
        name=body.name,
        slug=body.slug,
        description=body.description,
        topic_profile=body.topic_profile,
        sample_questions=body.sample_questions,
        languages=list(body.languages) if body.languages is not None else None,
        announcement_ttl_days=settings.announcement_ttl_days,
        contact_info=settings.contact_info,
    )
    return bot_out(await request.app.state.bots.update(ctx, bot_id, changes, ip_hash=_ip_hash(request)))


@router.post("/{institution_id}/bots/{bot_id}/delete", status_code=204, responses=ERRORS)
async def delete_bot(request: Request, bot_id: BotId, body: DeleteIn, ctx: OwnerRecentMfa) -> Response:
    await request.app.state.bots.delete(ctx, bot_id, body.confirm_name, ip_hash=_ip_hash(request))
    return Response(status_code=204)
