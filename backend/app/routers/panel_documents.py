"""Panel: a bot's documents — list, detail with versions and quality report, new version, delete
(Spec 05 Kaynaklar, ING-025). Thin shell over `DocumentService` and `SourceService`.

The new-version route, like the first upload, declares no body parameter: the raw
body is read only after `Editor` passed (see `panel_sources`).
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from app.i18n.messages import negotiate_language
from app.routers.panel_sources import (
    ERRORS,
    UPLOAD_BODY,
    BotId,
    DocumentId,
    FilenameHeader,
    _body,
    _declared_length,
    _filename,
    _ip_hash,
)
from app.schemas.documents import (
    DocumentDetailOut,
    DocumentsOut,
    VersionCreatedOut,
    document_detail_out,
    document_out,
    version_created_out,
)
from app.security.panel_auth import require_csrf
from app.security.tenant_auth import AnyMember, Editor

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-documents"], dependencies=[Depends(require_csrf)])

Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=128)]
# The panel shows the latest first: a bot's newest documents are the ones being watched.
Order = Annotated[Literal["oldest", "newest"], Query()]


@router.get("/{institution_id}/bots/{bot_id}/documents", responses=ERRORS)
async def list_documents(
    request: Request,
    bot_id: BotId,
    ctx: AnyMember,
    limit: Limit = 50,
    cursor: Cursor = None,
    order: Order = "oldest",
) -> DocumentsOut:
    page = await request.app.state.documents.list(ctx, bot_id, limit=limit, cursor=cursor, newest=order == "newest")
    lang = negotiate_language(request.headers.get("accept-language"))
    return DocumentsOut(items=[document_out(item, lang) for item in page.items], next_cursor=page.next_cursor)


@router.get("/{institution_id}/bots/{bot_id}/documents/{document_id}", responses=ERRORS)
async def get_document(request: Request, bot_id: BotId, document_id: DocumentId, ctx: AnyMember) -> DocumentDetailOut:
    view = await request.app.state.documents.get(ctx, bot_id, document_id)
    return document_detail_out(view, negotiate_language(request.headers.get("accept-language")))


@router.post(
    "/{institution_id}/bots/{bot_id}/documents/{document_id}/versions",
    status_code=201,
    responses=ERRORS,
    openapi_extra=UPLOAD_BODY,
)
async def upload_version(
    request: Request, bot_id: BotId, document_id: DocumentId, ctx: Editor, x_filename: FilenameHeader
) -> VersionCreatedOut:
    created = await request.app.state.sources.upload_version(
        ctx,
        bot_id,
        document_id,
        filename=_filename(x_filename),
        body=_body(request),
        declared_length=_declared_length(request),
        ip_hash=_ip_hash(request),
    )
    return version_created_out(created, negotiate_language(request.headers.get("accept-language")))


@router.post("/{institution_id}/bots/{bot_id}/documents/{document_id}/delete", status_code=204, responses=ERRORS)
async def delete_document(request: Request, bot_id: BotId, document_id: DocumentId, ctx: Editor) -> Response:
    await request.app.state.documents.delete(ctx, bot_id, document_id, ip_hash=_ip_hash(request))
    return Response(status_code=204)
