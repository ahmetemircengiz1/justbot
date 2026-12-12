"""Review queue response models (ING-041)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.services.content.review import ReviewItem

ReviewStatus = Literal["pending", "approved", "rejected"]
Flag = Literal["instruction", "role_tag", "special_token", "encoded_instruction", "hidden_characters", "repetition"]


class ReviewItemOut(BaseModel):
    document_id: str
    document_title: str
    version_no: int
    ordinal: int
    flags: list[Flag]
    status: ReviewStatus
    context_header: str
    text: str
    page_from: int | None
    page_to: int | None
    searchable: bool
    created_at: datetime


class ReviewQueueOut(BaseModel):
    items: list[ReviewItemOut]
    next_cursor: str | None


def review_item_out(item: ReviewItem) -> ReviewItemOut:
    return ReviewItemOut(
        document_id=item.document_public_id,
        document_title=item.document_title,
        version_no=item.version_no,
        ordinal=item.ordinal,
        flags=item.flags,  # type: ignore[arg-type]
        status=item.review_status,  # type: ignore[arg-type]
        context_header=item.context_header,
        text=item.text,
        page_from=item.page_from,
        page_to=item.page_to,
        searchable=item.is_active,
        created_at=item.created_at,
    )
