"""Source response models (Spec 02 §1, ING-054)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.i18n.messages import Lang, source_warning
from app.services.content.sources import SourceCreated

ContentType = Literal["pdf", "docx", "txt", "md", "html", "note"]


class SourceWarningOut(BaseModel):
    code: Literal["personal_data"]
    kinds: list[Literal["iban", "tckn"]]
    message: str


class SourceDocumentOut(BaseModel):
    id: str
    title: str
    filename: str | None
    content_type: ContentType
    byte_size: int
    pinned: bool


class SourceJobOut(BaseModel):
    id: str
    state: Literal["queued"]


class SourceCreatedOut(BaseModel):
    id: str
    kind: Literal["file", "note"]
    tier: int
    title: str
    status: Literal["pending"]
    created_at: datetime
    document: SourceDocumentOut
    job: SourceJobOut
    warnings: list[SourceWarningOut]


def source_created_out(view: SourceCreated, lang: Lang) -> SourceCreatedOut:
    warnings = []
    if view.personal_data:
        warnings.append(
            SourceWarningOut(
                code="personal_data",
                kinds=view.personal_data,  # type: ignore[arg-type]
                message=source_warning("personal_data", lang),
            )
        )
    return SourceCreatedOut(
        id=view.source_public_id,
        kind=view.kind,  # type: ignore[arg-type]
        tier=view.tier,
        title=view.title,
        status="pending",
        created_at=view.created_at,
        document=SourceDocumentOut(
            id=view.document_public_id,
            title=view.title,
            filename=view.filename,
            content_type=view.content_type,  # type: ignore[arg-type]
            byte_size=view.byte_size,
            pinned=view.pinned,
        ),
        job=SourceJobOut(id=view.job_public_id, state="queued"),
        warnings=warnings,
    )
