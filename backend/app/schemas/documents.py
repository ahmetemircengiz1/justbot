"""Document response models: list, detail with versions and the quality report (ING-025)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

from app.i18n.messages import QUALITY_WARNINGS, Lang, job_message, source_warning
from app.schemas.sources import ContentType, SourceWarningOut
from app.services.content.documents import DocumentView, VersionView
from app.services.content.job_states import WARNING_CODES
from app.services.content.parsed import META_COUNTS
from app.services.content.sources import VersionCreated

VersionStatus = Literal["pending", "ready", "failed"]


class QualityWarningOut(BaseModel):
    code: str
    message: str


class QualityOut(BaseModel):
    pages: int | None
    ocr_pages: int | None
    ocr_low_confidence_pages: int | None
    tables: int | None
    articles: int | None
    ocr_ratio: float | None
    warnings: list[QualityWarningOut]
    suggest_restructure: bool
    personal_data: SourceWarningOut | None


class VersionErrorOut(BaseModel):
    code: str
    message: str


class VersionOut(BaseModel):
    version_no: int
    status: VersionStatus
    current: bool
    error: VersionErrorOut | None
    byte_size: int
    page_count: int | None
    quality: QualityOut
    created_at: datetime
    parsed_at: datetime | None


class DocumentOut(BaseModel):
    id: str
    title: str
    filename: str | None
    content_type: ContentType
    pinned: bool
    expires_at: datetime | None
    source_id: str
    source_kind: Literal["file", "note", "crawl_section", "push"]
    source_status: Literal["pending", "active", "disabled"]
    tier: int
    current_version: VersionOut | None
    latest_version: VersionOut | None
    searchable_chunks: int
    pending_review: int
    created_at: datetime


class DocumentDetailOut(DocumentOut):
    versions: list[VersionOut]


class DocumentsOut(BaseModel):
    items: list[DocumentOut]
    next_cursor: str | None


class VersionJobOut(BaseModel):
    id: str
    state: Literal["queued"]


class VersionCreatedOut(BaseModel):
    document_id: str
    version_no: int
    content_type: ContentType
    filename: str
    byte_size: int
    created_at: datetime
    job: VersionJobOut
    warnings: list[SourceWarningOut]


def _personal(kinds: Any, lang: Lang) -> SourceWarningOut | None:
    if not isinstance(kinds, list) or not kinds:
        return None
    return SourceWarningOut(
        code="personal_data",
        kinds=[k for k in kinds if k in ("iban", "tckn")],  # type: ignore[misc]
        message=source_warning("personal_data", lang),
    )


def quality_out(quality: dict[str, Any], lang: Lang) -> QualityOut:
    def count(key: str) -> int | None:
        value = quality.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    ratio = quality.get("ocr_ratio")
    listed = quality.get("warnings")
    # Stored jsonb is not trusted to have the shape this code writes.
    warnings = [w for w in listed if isinstance(w, str) and w in QUALITY_WARNINGS] if isinstance(listed, list) else []
    return QualityOut(
        **{key: count(key) for key in META_COUNTS},
        ocr_ratio=float(ratio) if isinstance(ratio, int | float) and not isinstance(ratio, bool) else None,
        warnings=[QualityWarningOut(code=w, message=QUALITY_WARNINGS[w][lang]) for w in warnings],
        suggest_restructure=quality.get("suggest_restructure") is True,
        personal_data=_personal(quality.get("personal_data"), lang),
    )


def version_out(view: VersionView, lang: Lang) -> VersionOut:
    error = None
    if view.error_code is not None and view.error_code not in WARNING_CODES:
        error = VersionErrorOut(code=view.error_code, message=job_message(view.error_code, lang))
    return VersionOut(
        version_no=view.version_no,
        status=view.status,  # type: ignore[arg-type]
        current=view.current,
        error=error,
        byte_size=view.byte_size,
        page_count=view.page_count,
        quality=quality_out(view.quality, lang),
        created_at=view.created_at,
        parsed_at=view.parsed_at,
    )


def document_out(view: DocumentView, lang: Lang) -> DocumentOut:
    return DocumentOut(**_fields(view, lang))


def document_detail_out(view: DocumentView, lang: Lang) -> DocumentDetailOut:
    return DocumentDetailOut(**_fields(view, lang), versions=[version_out(v, lang) for v in view.versions or []])


def _fields(view: DocumentView, lang: Lang) -> dict[str, Any]:
    return {
        "id": view.public_id,
        "title": view.title,
        "filename": view.filename,
        "content_type": view.content_type,
        "pinned": view.pinned,
        "expires_at": view.expires_at,
        "source_id": view.source_public_id,
        "source_kind": view.source_kind,
        "source_status": view.source_status,
        "tier": view.tier,
        "current_version": version_out(view.current, lang) if view.current else None,
        "latest_version": version_out(view.latest, lang) if view.latest else None,
        "searchable_chunks": view.searchable_chunks,
        "pending_review": view.pending_review,
        "created_at": view.created_at,
    }


def version_created_out(view: VersionCreated, lang: Lang) -> VersionCreatedOut:
    warning = _personal(view.personal_data, lang)
    return VersionCreatedOut(
        document_id=view.document_public_id,
        version_no=view.version_no,
        content_type=view.content_type,  # type: ignore[arg-type]
        filename=view.filename,
        byte_size=view.byte_size,
        created_at=view.created_at,
        job=VersionJobOut(id=view.job_public_id, state="queued"),
        warnings=[warning] if warning else [],
    )
