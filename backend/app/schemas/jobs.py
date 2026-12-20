"""Job response models (Spec 02 §12, ING-120)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.i18n.messages import Lang, job_message
from app.services.content.job_states import WARNING_CODES
from app.services.content.jobs import JobView

JobState = Literal["queued", "sniffing", "parsing", "chunking", "scanning", "embedding", "indexing", "done", "failed", "crawling"]


class JobErrorOut(BaseModel):
    code: str
    message: str
    warning: bool


class JobOut(BaseModel):
    id: str
    kind: Literal["ingest", "reembed", "delete", "crawl"]
    state: JobState
    error: JobErrorOut | None
    bot_id: str | None
    document_id: str | None
    progress: dict[str, int]
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class JobsOut(BaseModel):
    items: list[JobOut]
    next_cursor: str | None


def job_error_out(code: str | None, lang: Lang) -> JobErrorOut | None:
    if code is None:
        return None
    return JobErrorOut(code=code, message=job_message(code, lang), warning=code in WARNING_CODES)


def job_out(view: JobView, lang: Lang) -> JobOut:
    return JobOut(
        id=view.public_id,
        kind=view.kind,  # type: ignore[arg-type]
        state=view.state,  # type: ignore[arg-type]
        error=job_error_out(view.error_code, lang),
        bot_id=view.bot_public_id,
        document_id=view.document_public_id,
        progress=view.progress,
        created_at=view.created_at,
        updated_at=view.updated_at,
        finished_at=view.finished_at,
    )
