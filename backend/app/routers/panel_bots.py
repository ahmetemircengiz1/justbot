"""Panel: an institution's bots (Spec 04 §7.4 role matrix, SEC-045, API-006, API-061).

Thin shell over `BotService`; authorization is the `require_role` dependency on
each route (roles read from the database), re-checked by the service on writes.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import AnyMember, Editor, Owner, OwnerRecentMfa
from app.schemas.bots import BotsOut, BotOut, StatusChangesOut, bot_out, status_changes_out
from app.models.content import MAX_STATUS_REASON, MIN_STATUS_REASON
from app.services.content.bots import DEFAULT_ANNOUNCEMENT_TTL_DAYS, KEEP, MAX_SAMPLE_QUESTIONS, BotChanges
from app.services.rag.rerank import MAX_TOP_K, MIN_TOP_K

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
TopK = Annotated[int, Field(ge=MIN_TOP_K, le=MAX_TOP_K)]
Reason = Annotated[str, Field(min_length=MIN_STATUS_REASON, max_length=MAX_STATUS_REASON)]


class BotSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    announcement_ttl_days: TtlDays | None = None
    contact_info: Contact | None = None
    # Absent: unchanged; null: back to the platform default (ARC-042).
    top_k: TopK | None = None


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


class StatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Why an owner stops a bot.
    reason: Reason


class PublishIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A publish goes through the publish gate (Spec 06 section 7): passed, a reason is optional;
    # an override of a failed gate (never of failed attacks) needs one, and names the run whose
    # result the owner read: a newer one is never overridden unseen.
    reason: Reason | None = None
    override_run_id: str | None = Field(default=None, min_length=1, max_length=40)


class DeleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # API-061: the caller types the bot's name to confirm the deletion.
    confirm_name: Name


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
        top_k=body.settings.top_k,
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
        top_k=settings.top_k if "top_k" in settings.model_fields_set else KEEP,
    )
    return bot_out(await request.app.state.bots.update(ctx, bot_id, changes, ip_hash=_ip_hash(request)))


@router.post("/{institution_id}/bots/{bot_id}/publish", responses=ERRORS)
async def publish_bot(request: Request, bot_id: BotId, body: PublishIn, ctx: OwnerRecentMfa) -> BotOut:
    view = await request.app.state.bots.set_status(
        ctx, bot_id, "published", body.reason, override_run=body.override_run_id, ip_hash=_ip_hash(request)
    )
    return bot_out(view)


@router.post("/{institution_id}/bots/{bot_id}/pause", responses=ERRORS)
async def pause_bot(request: Request, bot_id: BotId, body: StatusIn, ctx: Owner) -> BotOut:
    # No fresh TOTP: pausing only takes a bot off the air, and it must be quick in an incident.
    view = await request.app.state.bots.set_status(ctx, bot_id, "paused", body.reason, ip_hash=_ip_hash(request))
    return bot_out(view)


@router.get("/{institution_id}/bots/{bot_id}/status-changes", responses=ERRORS)
async def bot_status_changes(request: Request, bot_id: BotId, ctx: AnyMember) -> StatusChangesOut:
    return status_changes_out(await request.app.state.bots.status_changes(ctx, bot_id))


@router.post("/{institution_id}/bots/{bot_id}/delete", status_code=204, responses=ERRORS)
async def delete_bot(request: Request, bot_id: BotId, body: DeleteIn, ctx: OwnerRecentMfa) -> Response:
    await request.app.state.bots.delete(ctx, bot_id, body.confirm_name, ip_hash=_ip_hash(request))
    return Response(status_code=204)
