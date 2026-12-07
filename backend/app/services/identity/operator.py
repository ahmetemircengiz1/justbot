"""Operator commands behind manage.py (bootstrap of the first platform staff).

They run as the maintenance role (`justbot_maint`), never inside the API
process, and write an audit entry with actor type `system` for every change.
Staff changes are recorded in the platform tenant's chain.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert

from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import PLATFORM_INSTITUTION_ID
from app.models import Institution, PlatformStaff, User
from app.models.identity import STAFF_ROLES
from app.services.audit.chain import record as audit_record
from app.services.identity.domains import normalize_domains, normalize_email
from app.services.identity.invites import Actor, StoredInvite, store_invite

SYSTEM = Actor(user_id=None, public_id=None, kind="system")


class OperatorError(Exception):
    """A command that cannot be carried out; the message is safe to print."""


async def set_platform_domains(db: Database, domains: list[str], now: datetime) -> list[str]:
    try:
        normalized = normalize_domains(domains)
    except ValueError:
        raise OperatorError("invalid domain list") from None
    async with tenant_session(db, PLATFORM_INSTITUTION_ID) as s:
        await s.execute(
            update(Institution)
            .where(Institution.id == PLATFORM_INSTITUTION_ID)
            .values(allowed_email_domains=normalized, updated_at=now)
        )
        await audit_record(
            s,
            institution_id=PLATFORM_INSTITUTION_ID,
            actor_type="system",
            action="institution.domains_changed",
            target="inst_platform",
            metadata={"domains": len(normalized)},
        )
    return normalized


async def invite_by_slug(db: Database, slug: str, email: str, role: str, now: datetime) -> StoredInvite:
    async with tenant_session(db, PLATFORM_INSTITUTION_ID) as s:
        institution_id = (
            await s.execute(select(Institution.id).where(Institution.slug == slug))
        ).scalar_one_or_none()
    if institution_id is None:
        raise OperatorError("no institution with that slug")
    try:
        return await store_invite(db, institution_id, email, role, SYSTEM, first_owner_only=False, now=now, ip_hash=None)
    except ProblemError as exc:
        raise OperatorError(f"invite refused: {exc.code} (institution active? address in its domains?)") from None


async def _user_by_email(s, email: str):
    """Looked up in the same normalized form invites store addresses in."""
    try:
        address = normalize_email(email)
    except ValueError:
        raise OperatorError("not a valid e-mail address") from None
    return (await s.execute(select(User.id, User.public_id).where(User.email == address))).first()


async def grant_staff(db: Database, email: str, role: str, now: datetime) -> None:
    if role not in STAFF_ROLES:
        raise OperatorError("role must be one of: " + ", ".join(STAFF_ROLES))
    async with tenant_session(db, PLATFORM_INSTITUTION_ID) as s:
        user = await _user_by_email(s, email)
        if user is None:
            raise OperatorError("no account with that address (accept an invite first)")
        await s.execute(
            insert(PlatformStaff)
            .values(user_id=user.id, role=role, created_at=now)
            .on_conflict_do_update(index_elements=[PlatformStaff.user_id], set_={"role": role})
        )
        await audit_record(
            s,
            institution_id=PLATFORM_INSTITUTION_ID,
            actor_type="system",
            action="staff.granted",
            target=user.public_id,
            metadata={"role": role},
        )


async def revoke_staff(db: Database, email: str) -> bool:
    async with tenant_session(db, PLATFORM_INSTITUTION_ID) as s:
        user = await _user_by_email(s, email)
        if user is None:
            return False
        removed = (
            await s.execute(delete(PlatformStaff).where(PlatformStaff.user_id == user.id).returning(PlatformStaff.user_id))
        ).first()
        if removed is None:
            return False
        await audit_record(
            s,
            institution_id=PLATFORM_INSTITUTION_ID,
            actor_type="system",
            action="staff.revoked",
            target=user.public_id,
        )
    return True
