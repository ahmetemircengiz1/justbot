"""Panel: an institution's widgets and their publishable keys (Spec 04 §7.4, SEC-090, API-061).

Thin shell over `WidgetService`. The plain `pk_` key appears only in the answers to a create
and a rotation; every other answer shows its prefix.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import AnyMember, Editor
from app.services.widgets.service import WidgetCreated, WidgetSpec, WidgetView

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-widgets"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 409: PROBLEM}
WidgetId = Annotated[str, Path(min_length=1, max_length=40)]
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]
Name = Annotated[str, Field(min_length=1, max_length=120)]
Origins = Annotated[list[Annotated[str, Field(min_length=1, max_length=255)]], Field(max_length=20)]
BotIds = Annotated[list[Annotated[str, Field(min_length=1, max_length=40)]], Field(max_length=10)]


class ThemeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    primary_color: str = Field(default="#1F4E79", min_length=7, max_length=7)
    position: Literal["right", "left"] = "right"
    default_language: Literal["tr", "en"] = "tr"


class UsageLimitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_allowance: int | None = Field(default=None, ge=1, le=1000)
    question_window_hours: int | None = Field(default=None, ge=1, le=168)


class WidgetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    allowed_origins: Origins = []
    theme: ThemeIn = ThemeIn()
    usage_limit: UsageLimitIn = UsageLimitIn()
    privacy_url: str = Field(default="", max_length=500)
    direct_access: bool = False
    bot_ids: BotIds = []


class WidgetPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    allowed_origins: Origins | None = None
    theme: ThemeIn | None = None
    usage_limit: UsageLimitIn | None = None
    privacy_url: str | None = Field(default=None, max_length=500)
    auto_routing: bool | None = None
    direct_access: bool | None = None
    status: Literal["active", "disabled"] | None = None
    bot_ids: BotIds | None = None


class DeleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_name: Name  # API-061


class ThemeOut(BaseModel):
    primary_color: str
    position: Literal["right", "left"]
    default_language: Literal["tr", "en"]


class UsageLimitOut(BaseModel):
    question_allowance: int | None
    question_window_hours: int | None


class WidgetOut(BaseModel):
    id: str
    name: str
    allowed_origins: list[str]
    theme: ThemeOut
    usage_limit: UsageLimitOut
    privacy_url: str
    auto_routing: bool
    direct_access: bool
    human_check_mode: Literal["invisible", "always"]
    status: Literal["active", "disabled"]
    key_prefix: str
    key_rotated_at: datetime
    bot_ids: list[str]
    created_at: datetime
    updated_at: datetime


class WidgetsOut(BaseModel):
    items: list[WidgetOut]
    next_cursor: str | None


class WidgetKeyOut(BaseModel):
    """The plain key, shown this once (SEC-090)."""

    widget: WidgetOut
    key: str


def widget_out(view: WidgetView) -> WidgetOut:
    return WidgetOut(
        id=view.public_id,
        name=view.name,
        allowed_origins=view.allowed_origins,
        theme=ThemeOut(**view.theme.to_json()),  # type: ignore[arg-type]
        usage_limit=UsageLimitOut(
            question_allowance=view.usage_limit.question_allowance,
            question_window_hours=view.usage_limit.question_window_hours,
        ),
        privacy_url=view.privacy_url,
        auto_routing=view.auto_routing,
        direct_access=view.direct_access,
        human_check_mode=view.human_check_mode,  # type: ignore[arg-type]
        status=view.status,  # type: ignore[arg-type]
        key_prefix=view.key_prefix,
        key_rotated_at=view.key_rotated_at,
        bot_ids=view.bot_ids,
        created_at=view.created_at,
        updated_at=view.updated_at,
    )


def _key_out(created: WidgetCreated) -> WidgetKeyOut:
    return WidgetKeyOut(widget=widget_out(created.widget), key=created.key)


def _ip_hash(request: Request) -> str | None:
    return request.app.state.sessions.ip_key(client_ip(request))


@router.get("/{institution_id}/widgets", responses=ERRORS)
async def list_widgets(request: Request, ctx: AnyMember, limit: Limit = 50, cursor: Cursor = None) -> WidgetsOut:
    page = await request.app.state.widgets.list(ctx, limit=limit, cursor=cursor)
    return WidgetsOut(items=[widget_out(w) for w in page.items], next_cursor=page.next_cursor)


@router.post("/{institution_id}/widgets", status_code=201, responses=ERRORS)
async def create_widget(request: Request, body: WidgetIn, ctx: Editor) -> WidgetKeyOut:
    spec = WidgetSpec(
        name=body.name,
        allowed_origins=list(body.allowed_origins),
        theme=body.theme.model_dump(),
        question_allowance=body.usage_limit.question_allowance,
        question_window_hours=body.usage_limit.question_window_hours,
        set_usage_limit=True,
        privacy_url=body.privacy_url,
        direct_access=body.direct_access,
        bot_ids=list(body.bot_ids),
    )
    return _key_out(await request.app.state.widgets.create(ctx, spec, ip_hash=_ip_hash(request)))


@router.get("/{institution_id}/widgets/{widget_id}", responses=ERRORS)
async def get_widget(request: Request, widget_id: WidgetId, ctx: AnyMember) -> WidgetOut:
    return widget_out(await request.app.state.widgets.get(ctx, widget_id))


@router.patch("/{institution_id}/widgets/{widget_id}", responses=ERRORS)
async def update_widget(request: Request, widget_id: WidgetId, body: WidgetPatch, ctx: Editor) -> WidgetOut:
    spec = WidgetSpec(
        name=body.name,
        allowed_origins=list(body.allowed_origins) if body.allowed_origins is not None else None,
        theme=body.theme.model_dump() if body.theme is not None else None,
        question_allowance=body.usage_limit.question_allowance if body.usage_limit else None,
        question_window_hours=body.usage_limit.question_window_hours if body.usage_limit else None,
        set_usage_limit=body.usage_limit is not None,
        privacy_url=body.privacy_url,
        auto_routing=body.auto_routing,
        direct_access=body.direct_access,
        status=body.status,
        bot_ids=list(body.bot_ids) if body.bot_ids is not None else None,
    )
    return widget_out(await request.app.state.widgets.update(ctx, widget_id, spec, ip_hash=_ip_hash(request)))


@router.post("/{institution_id}/widgets/{widget_id}/rotate-key", responses=ERRORS)
async def rotate_widget_key(request: Request, widget_id: WidgetId, ctx: Editor) -> WidgetKeyOut:
    return _key_out(await request.app.state.widgets.rotate_key(ctx, widget_id, ip_hash=_ip_hash(request)))


@router.post("/{institution_id}/widgets/{widget_id}/delete", status_code=204, responses=ERRORS)
async def delete_widget(request: Request, widget_id: WidgetId, body: DeleteIn, ctx: Editor) -> Response:
    await request.app.state.widgets.delete(ctx, widget_id, body.confirm_name, ip_hash=_ip_hash(request))
    return Response(status_code=204)
