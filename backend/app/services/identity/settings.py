"""An institution's own settings (#113, Spec 05 section 6.1, SEC-030, SEC-132).

Owners set the student-number format (a template compiled by `services/privacy/pii.py`; every
masking step and the output guard read it from the institution row) and the conversation
retention period (1..90 days). Shortening the period also brings existing conversations forward
(`cap_conversation_retention`, migration 021); lengthening it never extends one already stored.
Each change is written to the audit chain without the format itself (only that it changed).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.models import Institution, Membership
from app.services.audit.chain import record as audit_record
from app.services.identity.members import TenantPrincipal
from app.services.privacy import pii

MIN_RETENTION_DAYS: Final = 1
MAX_RETENTION_DAYS: Final = 90  # SEC-132: the platform's ceiling
_CAP = text("SELECT cap_conversation_retention()")


class _Unset:
    pass


UNSET: Final = _Unset()


@dataclass(frozen=True)
class InstitutionSettings:
    student_number_format: str | None
    conversation_retention_days: int


@dataclass(frozen=True)
class SettingsChange:
    settings: InstitutionSettings
    conversations_capped: int


def retention(days: int) -> timedelta:
    """A new conversation's lifetime for the institution's period (clamped to the platform's)."""
    return timedelta(days=max(MIN_RETENTION_DAYS, min(int(days), MAX_RETENTION_DAYS)))


def checked_format(value: str | None) -> str | None:
    """The format to store: None clears it (blank too); anything else must compile."""
    if value is None or not value.strip():
        return None
    spec = value.strip()
    try:
        pii.compile_student_format(spec)
    except ValueError:
        raise ProblemError(422, "invalid_student_number_format") from None
    return spec


def checked_days(value: int) -> int:
    if isinstance(value, bool) or not MIN_RETENTION_DAYS <= value <= MAX_RETENTION_DAYS:
        raise ProblemError(422, "invalid_retention_days")
    return value


class SettingsService:
    def __init__(self, db: Database, clock: Clock) -> None:
        self._db = db
        self._clock = clock

    async def get(self, ctx: TenantPrincipal) -> InstitutionSettings:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            row = (
                await s.execute(
                    select(Institution.student_number_format, Institution.conversation_retention_days).where(
                        Institution.id == ctx.institution_id
                    )
                )
            ).one_or_none()
        if row is None:
            raise ProblemError(404, "not_found")
        return InstitutionSettings(row.student_number_format, row.conversation_retention_days)

    async def update(
        self,
        ctx: TenantPrincipal,
        *,
        student_number_format: str | None | _Unset = UNSET,
        conversation_retention_days: int | _Unset = UNSET,
        ip_hash: str | None,
    ) -> SettingsChange:
        new_format = UNSET if isinstance(student_number_format, _Unset) else checked_format(student_number_format)
        new_days = UNSET if isinstance(conversation_retention_days, _Unset) else checked_days(conversation_retention_days)
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            current = await self._locked(s, ctx)
            values: dict[str, object] = {}
            if not isinstance(new_format, _Unset) and new_format != current.student_number_format:
                values["student_number_format"] = new_format
            if not isinstance(new_days, _Unset) and new_days != current.conversation_retention_days:
                values["conversation_retention_days"] = new_days
            capped = 0
            if values:
                await s.execute(
                    update(Institution)
                    .where(Institution.id == ctx.institution_id)
                    .values(**values, updated_at=self._clock())
                )
                if not isinstance(new_days, _Unset) and new_days < current.conversation_retention_days:
                    # Reads the period just saved (same transaction); never a value of its own.
                    capped = int((await s.execute(_CAP)).scalar_one())
                await audit_record(
                    s,
                    institution_id=ctx.institution_id,
                    actor_type="user",
                    actor_id=ctx.user_public_id,
                    action="institution.settings_changed",
                    metadata={
                        # The format is not logged: only that it changed, and whether one is set.
                        "student_format_changed": "student_number_format" in values,
                        "student_format_set": (
                            values["student_number_format"] is not None
                            if "student_number_format" in values
                            else current.student_number_format is not None
                        ),
                        "retention_from": current.conversation_retention_days,
                        "retention_to": values.get("conversation_retention_days", current.conversation_retention_days),
                        "conversations_capped": capped,
                    },
                    ip_hash=ip_hash,
                )
        settings = InstitutionSettings(
            values.get("student_number_format", current.student_number_format),  # type: ignore[arg-type]
            values.get("conversation_retention_days", current.conversation_retention_days),  # type: ignore[arg-type]
        )
        return SettingsChange(settings, capped)

    @staticmethod
    async def _locked(s: AsyncSession, ctx: TenantPrincipal) -> InstitutionSettings:
        """The institution's row, locked; the caller is checked again to still be an owner (a
        demotion committed meanwhile must not leave a change through)."""
        row = (
            await s.execute(
                select(
                    Institution.status, Institution.student_number_format, Institution.conversation_retention_days
                )
                .where(Institution.id == ctx.institution_id)
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            raise ProblemError(404, "not_found")
        own = (
            await s.execute(
                select(Membership.role).where(
                    Membership.institution_id == ctx.institution_id, Membership.user_id == ctx.user_id
                )
            )
        ).scalar_one_or_none()
        if own != "owner" or row.status == "suspended":
            raise ProblemError(403, "forbidden")
        return InstitutionSettings(row.student_number_format, row.conversation_retention_days)


__all__ = [
    "MAX_RETENTION_DAYS",
    "MIN_RETENTION_DAYS",
    "InstitutionSettings",
    "SettingsChange",
    "SettingsService",
    "UNSET",
    "checked_days",
    "checked_format",
    "retention",
]
