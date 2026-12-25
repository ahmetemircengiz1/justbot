"""Panel: the platform's shared legislation collections, and which a bot reads (ING-110, ING-111).
Reading for every member; turning one on or off for editors and owners."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, ConfigDict

from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import AnyMember, Editor
from app.services.content.collections import CollectionView

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-collections"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM}
BotId = Annotated[str, Path(min_length=1, max_length=40)]
CollectionId = Annotated[str, Path(min_length=1, max_length=40)]


class CollectionOut(BaseModel):
    id: str
    name: str
    description: str
    official_url: str
    effective_date: date | None
    documents: int
    updated_at: datetime
    enabled: bool


class CollectionsOut(BaseModel):
    items: list[CollectionOut]


class CollectionSwitchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


def _out(view: CollectionView) -> CollectionOut:
    return CollectionOut(
        id=view.public_id,
        name=view.name,
        description=view.description,
        official_url=view.official_url,
        effective_date=view.effective_date,
        documents=view.documents,
        updated_at=view.updated_at,
        enabled=view.enabled,
    )


@router.get("/{institution_id}/bots/{bot_id}/collections", responses=ERRORS)
async def list_collections(request: Request, bot_id: BotId, ctx: AnyMember) -> CollectionsOut:
    views = await request.app.state.collections.list(ctx, bot_id)
    return CollectionsOut(items=[_out(v) for v in views])


@router.put("/{institution_id}/bots/{bot_id}/collections/{collection_id}", status_code=204, responses=ERRORS)
async def switch_collection(
    request: Request, bot_id: BotId, collection_id: CollectionId, body: CollectionSwitchIn, ctx: Editor
) -> Response:
    ip_hash = request.app.state.sessions.ip_key(client_ip(request))
    await request.app.state.collections.set_enabled(ctx, bot_id, collection_id, enabled=body.enabled, ip_hash=ip_hash)
    return Response(status_code=204)
