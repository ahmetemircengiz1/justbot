"""Panel: an institution's own settings (#113, Spec 05 section 6.1, SEC-030, SEC-132, SEC-045).

Owners read them; a change needs a recent TOTP and is audited. Thin shell over `SettingsService`.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from app.errors import ProblemError
from app.security.panel_auth import client_ip, require_csrf
from app.security.tenant_auth import Owner, OwnerRecentMfa
from app.services.identity.settings import MAX_RETENTION_DAYS, MIN_RETENTION_DAYS, UNSET, InstitutionSettings

router = APIRouter(prefix="/admin/api/institutions", tags=["panel-settings"], dependencies=[Depends(require_csrf)])

PROBLEM = {"description": "Problem details (RFC 9457)"}
ERRORS: dict[int | str, dict[str, str]] = {400: PROBLEM, 401: PROBLEM, 403: PROBLEM, 404: PROBLEM, 422: PROBLEM}


class SettingsOut(BaseModel):
    student_number_format: str | None
    conversation_retention_days: int
    max_retention_days: int


class SettingsChangeOut(SettingsOut):
    conversations_capped: int


class SettingsIn(BaseModel):
    """Only the fields sent change; `student_number_format: null` (or blank) clears the format."""

    model_config = ConfigDict(extra="forbid")

    student_number_format: str | None = Field(default=None, max_length=64)
    conversation_retention_days: int | None = Field(default=None, ge=MIN_RETENTION_DAYS, le=MAX_RETENTION_DAYS, strict=True)


def _out(settings: InstitutionSettings) -> SettingsOut:
    return SettingsOut(
        student_number_format=settings.student_number_format,
        conversation_retention_days=settings.conversation_retention_days,
        max_retention_days=MAX_RETENTION_DAYS,
    )


@router.get("/{institution_id}/settings", responses=ERRORS)
async def read_settings(request: Request, ctx: Owner) -> SettingsOut:
    return _out(await request.app.state.institution_settings.get(ctx))


@router.patch("/{institution_id}/settings", responses=ERRORS)
async def change_settings(request: Request, body: SettingsIn, ctx: OwnerRecentMfa) -> SettingsChangeOut:
    sent = body.model_fields_set
    if not sent:
        raise ProblemError(400, "invalid_request")
    if "conversation_retention_days" in sent and body.conversation_retention_days is None:
        raise ProblemError(422, "invalid_retention_days")
    change = await request.app.state.institution_settings.update(
        ctx,
        student_number_format=body.student_number_format if "student_number_format" in sent else UNSET,
        conversation_retention_days=body.conversation_retention_days if "conversation_retention_days" in sent else UNSET,  # type: ignore[arg-type]
        ip_hash=request.app.state.sessions.ip_key(client_ip(request)),
    )
    return SettingsChangeOut(**_out(change.settings).model_dump(), conversations_capped=change.conversations_capped)
