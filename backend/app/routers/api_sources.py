"""Institution API: content pushed with a `sources:write` key, and its jobs (Spec 05 section 4).

A file is sent like the panel's: the raw body, its name in `X-Filename` (percent-encoded) and its
id in `X-External-Id`, so nothing of it is read before the key, the quota and the rate were
checked.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, Path, Request, Response
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.i18n.messages import negotiate_language, source_warning
from app.routers.panel_sources import UPLOAD_BODY, FilenameHeader, _body, _declared_length, _filename, _ip_hash
from app.schemas.jobs import JobOut, job_out
from app.schemas.sources import ContentType, SourceWarningOut
from app.security.api_key_auth import AnyKey, SourcesKey
from app.services.api_keys.idempotency import fingerprint
from app.services.api_keys.service import KeyPrincipal
from app.services.content.push import MAX_URL, PAGE_MAX_CHARS, Pushed
from app.services.content.sources import MAX_TITLE, NOTE_MAX_CHARS

router = APIRouter(prefix="/v1", tags=["institution-api"])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, Any]] = {
    code: PROBLEM for code in (400, 401, 403, 404, 408, 409, 413, 415, 422, 429, 503)
}
BotId = Annotated[str, Path(min_length=1, max_length=40)]
JobId = Annotated[str, Path(min_length=1, max_length=40)]
ExternalId = Annotated[str, Field(min_length=1, max_length=200)]
ExternalIdPath = Annotated[str, Path(min_length=1, max_length=200)]
ExternalIdHeader = Annotated[str, Header(alias="X-External-Id", min_length=1, max_length=200)]
TitleHeader = Annotated[str | None, Header(alias="X-Title", min_length=1, max_length=3 * 4 * MAX_TITLE)]
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=255)]


class NoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, Field(min_length=1, max_length=MAX_TITLE)]
    body_markdown: Annotated[str, Field(min_length=1, max_length=NOTE_MAX_CHARS + 2000)]
    pinned: bool = False


class NoteIn(NoteBody):
    external_id: ExternalId


class PageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_id: ExternalId
    url: Annotated[str, Field(min_length=1, max_length=MAX_URL)]
    title: Annotated[str, Field(min_length=1, max_length=MAX_TITLE)]
    html: Annotated[str | None, Field(min_length=1, max_length=PAGE_MAX_CHARS)] = None
    text: Annotated[str | None, Field(min_length=1, max_length=PAGE_MAX_CHARS)] = None
    published_at: AwareDatetime | None = None
    pinned: bool = False

    @model_validator(mode="after")
    def one_content(self) -> PageIn:
        if (self.html is None) == (self.text is None):
            raise ValueError("send either html or text")
        return self


class PushedOut(BaseModel):
    source_id: str
    external_id: str
    kind: Literal["file", "note", "push"]
    title: str
    document_id: str
    content_type: ContentType
    version_no: int
    byte_size: int
    outcome: Literal["created", "updated", "unchanged"]
    awaiting_approval: bool  # an editor still has to let this source in, in the panel
    job_id: str | None
    warnings: list[SourceWarningOut]


def _out(request: Request, pushed: Pushed) -> dict[str, Any]:
    warnings = []
    if pushed.personal_data:
        lang = negotiate_language(request.headers.get("accept-language"))
        warnings.append(
            SourceWarningOut(
                code="personal_data",
                kinds=pushed.personal_data,  # type: ignore[arg-type]
                message=source_warning("personal_data", lang),
            )
        )
    return PushedOut(
        source_id=pushed.source_public_id,
        external_id=pushed.external_id,
        kind=pushed.kind,  # type: ignore[arg-type]
        title=pushed.title,
        document_id=pushed.document_public_id,
        content_type=pushed.content_type,  # type: ignore[arg-type]
        version_no=pushed.version_no,
        byte_size=pushed.byte_size,
        outcome=pushed.outcome,
        awaiting_approval=pushed.awaiting_approval,
        job_id=pushed.job_public_id,
        warnings=warnings,
    ).model_dump(mode="json")


async def _once(
    request: Request, key: KeyPrincipal, header: str | None, what: str, push: Callable[[], Awaitable[Pushed]]
) -> JSONResponse:
    async def work() -> tuple[int, dict[str, Any]]:
        pushed = await push()
        return (200 if pushed.outcome == "unchanged" else 202), _out(request, pushed)

    asked = fingerprint(request.method, request.url.path, what)
    (status, body), replayed = await request.app.state.idempotent.run(key, header, asked, work)
    return JSONResponse(body, status_code=status, headers={"Idempotency-Replayed": "true"} if replayed else None)


async def _note(
    request: Request, bot_id: str, external_id: str, body: NoteBody, key: KeyPrincipal, header: str | None
) -> JSONResponse:
    async def push() -> Pushed:
        return await request.app.state.push.push_note(
            key,
            bot_id,
            external_id=external_id,
            title=body.title,
            body_markdown=body.body_markdown,
            pinned=body.pinned,
            ip_hash=_ip_hash(request),
        )

    return await _once(request, key, header, body.model_dump_json(), push)


ACCEPTED: dict[str, Any] = {
    "status_code": 202,
    "response_model": PushedOut,
    "responses": {**ERRORS, 200: {"model": PushedOut, "description": "Already the latest version"}},
}


@router.post("/bots/{bot_id}/sources/notes", **ACCEPTED)
async def push_note(
    request: Request, bot_id: BotId, body: NoteIn, key: SourcesKey, idempotency_key: IdempotencyKey = None
) -> JSONResponse:
    return await _note(request, bot_id, body.external_id, body, key, idempotency_key)


@router.put("/bots/{bot_id}/sources/notes/{external_id}", **ACCEPTED)
async def put_note(
    request: Request,
    bot_id: BotId,
    external_id: ExternalIdPath,
    body: NoteBody,
    key: SourcesKey,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    return await _note(request, bot_id, external_id, body, key, idempotency_key)


@router.post("/bots/{bot_id}/sources/pages", **ACCEPTED)
async def push_page(
    request: Request, bot_id: BotId, body: PageIn, key: SourcesKey, idempotency_key: IdempotencyKey = None
) -> JSONResponse:
    async def push() -> Pushed:
        return await request.app.state.push.push_page(
            key,
            bot_id,
            external_id=body.external_id,
            title=body.title,
            url=body.url,
            content=body.html if body.html is not None else body.text,
            content_type="html" if body.html is not None else "txt",
            published_at=body.published_at,
            pinned=body.pinned,
            ip_hash=_ip_hash(request),
        )

    return await _once(request, key, idempotency_key, body.model_dump_json(), push)


@router.post("/bots/{bot_id}/sources/files", openapi_extra=UPLOAD_BODY, **ACCEPTED)
async def push_file(
    request: Request,
    bot_id: BotId,
    key: SourcesKey,
    x_filename: FilenameHeader,
    x_external_id: ExternalIdHeader,
    x_title: TitleHeader = None,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    filename, title = _filename(x_filename), None if x_title is None else _filename(x_title)
    length = _declared_length(request)

    async def push() -> Pushed:
        return await request.app.state.push.push_file(
            key,
            bot_id,
            external_id=x_external_id,
            filename=filename,
            title=title,
            body=_body(request),
            declared_length=length,
            ip_hash=_ip_hash(request),
        )

    return await _once(request, key, idempotency_key, fingerprint(x_external_id, filename, title, length), push)


@router.delete("/bots/{bot_id}/sources/notes/{external_id}", status_code=204, responses=ERRORS)
async def delete_note(request: Request, bot_id: BotId, external_id: ExternalIdPath, key: SourcesKey) -> Response:
    await request.app.state.push.remove(key, bot_id, external_id, notes_only=True, ip_hash=_ip_hash(request))
    return Response(status_code=204)


@router.delete("/bots/{bot_id}/sources/{external_id}", status_code=204, responses=ERRORS)
async def delete_source(request: Request, bot_id: BotId, external_id: ExternalIdPath, key: SourcesKey) -> Response:
    await request.app.state.push.remove(key, bot_id, external_id, notes_only=False, ip_hash=_ip_hash(request))
    return Response(status_code=204)


class CrawlOut(BaseModel):
    job_ids: list[str]  # one per active target; a crawl still running is named, not doubled


@router.post("/bots/{bot_id}/crawl", status_code=202, responses=ERRORS)
async def start_crawl(request: Request, bot_id: BotId, key: SourcesKey) -> CrawlOut:
    return CrawlOut(job_ids=await request.app.state.crawl.run_for_key(key, bot_id))


@router.get("/jobs/{job_id}", responses=ERRORS)
async def get_job(request: Request, job_id: JobId, key: AnyKey) -> JobOut:
    view = await request.app.state.jobs.get_for_key(key, job_id)
    return job_out(view, negotiate_language(request.headers.get("accept-language")))
