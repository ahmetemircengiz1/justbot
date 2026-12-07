"""Support access grants (SEC-050, SEC-051; decision record 2026-12-07-destek-erisim-izinleri).

Owners grant one named staff member a scope (`metadata` or `content`) for at
most 72 hours, and can revoke it. Staff reach institution data only through
`open_support_session`, which reads a valid grant in the same transaction
as the data (`FOR SHARE`), writes `support.accessed` to the audit chain and,
first, makes sure the owners have been notified (first access, then at most
once an hour per grant). A notice that is due but cannot be sent refuses
the access (503): no unreported access.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy import and_, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session, user_session
from app.errors import ProblemError
from app.i18n.mail import support_message
from app.ids import PLATFORM_INSTITUTION_ID, is_public_id, public_id, uuid7
from app.models import Institution, Membership, SupportAccessGrant, User
from app.models.identity import SUPPORT_SCOPES
from app.providers.base import ProviderError
from app.providers.mailer import Mailer
from app.security.cursor import CursorCodec, Position
from app.services.audit.chain import record as audit_record
from app.services.identity.domains import normalize_email
from app.services.identity.invites import Actor
from app.services.identity.members import MAX_PAGE, Page, TenantPrincipal
from app.services.limits.base import call_redis

logger = logging.getLogger(__name__)

MAX_GRANT = timedelta(hours=72)
NOTICE_INTERVAL = timedelta(hours=1)
NOTICE_KEY_PREFIX = "notify:support:"
_STAFF_LOOKUP = text("SELECT support_staff_lookup(:email)")
_STAFF_EMAIL = text("SELECT support_staff_email(:staff)")


@dataclass(frozen=True)
class GrantView:
    public_id: str
    staff_email: str | None
    scope: str
    reason: str
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    active: bool


@dataclass(frozen=True)
class StaffGrantView:
    public_id: str
    institution_public_id: str
    institution_name: str
    scope: str
    expires_at: datetime


@dataclass(frozen=True)
class SupportContext:
    """An open support session: staff, institution and the grant that allows it."""

    session: AsyncSession
    institution_id: uuid.UUID
    grant_public_id: str
    scope: str


def _covers(granted: str, needed: str) -> bool:
    return granted == needed or (granted == "content" and needed == "metadata")


class SupportService:
    def __init__(self, db: Database, redis: Redis, mailer: Mailer | None, cursors: CursorCodec, clock: Clock) -> None:
        self._db = db
        self._redis = redis
        self._mailer = mailer
        self._cursors = cursors
        self._clock = clock

    # --- owner side -----------------------------------------------------------------------

    async def grant(
        self, ctx: TenantPrincipal, *, staff_email: str, scope: str, hours: int, reason: str, ip_hash: str | None
    ) -> GrantView:
        if scope not in SUPPORT_SCOPES or not 1 <= hours <= MAX_GRANT.total_seconds() // 3600:
            raise ProblemError(400, "invalid_request")
        try:
            address = normalize_email(staff_email)
        except ValueError:
            raise ProblemError(400, "invalid_request") from None
        now = self._clock()
        expires_at = now + timedelta(hours=hours)
        grant_public_id = public_id("sag")
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await self._lock_as_owner(s, ctx)
            staff_id = (await s.execute(_STAFF_LOOKUP, {"email": address})).scalar_one_or_none()
            if staff_id is None or staff_id == ctx.user_id:
                raise ProblemError(400, "invalid_request")
            s.add(
                SupportAccessGrant(
                    id=uuid7(),
                    public_id=grant_public_id,
                    institution_id=ctx.institution_id,
                    staff_user_id=staff_id,
                    granted_by=ctx.user_id,
                    scope=scope,
                    reason=reason,
                    created_at=now,
                    expires_at=expires_at,
                )
            )
            await s.flush()
            await audit_record(
                s,
                institution_id=ctx.institution_id,
                actor_type="user",
                actor_id=ctx.user_public_id,
                action="support.granted",
                target=grant_public_id,
                metadata={"scope": scope, "hours": hours},
                ip_hash=ip_hash,
            )
            owners, institution_name = await self._owners(s, ctx.institution_id)
        await self._notify_quietly(owners, "granted", institution_name, address, scope, expires_at)
        return GrantView(grant_public_id, address, scope, reason, now, expires_at, None, True)

    async def revoke(self, ctx: TenantPrincipal, grant_public_id: str, *, ip_hash: str | None) -> None:
        if not is_public_id(grant_public_id, "sag"):
            raise ProblemError(404, "not_found")
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await self._lock_as_owner(s, ctx)
            revoked = (
                await s.execute(
                    update(SupportAccessGrant)
                    .where(
                        SupportAccessGrant.institution_id == ctx.institution_id,
                        SupportAccessGrant.public_id == grant_public_id,
                        SupportAccessGrant.revoked_at.is_(None),
                        SupportAccessGrant.expires_at > now,
                    )
                    .values(revoked_at=now)
                    .returning(SupportAccessGrant.scope, SupportAccessGrant.staff_user_id)
                )
            ).first()
            if revoked is None:
                raise ProblemError(404, "not_found")
            await audit_record(
                s,
                institution_id=ctx.institution_id,
                actor_type="user",
                actor_id=ctx.user_public_id,
                action="support.revoked",
                target=grant_public_id,
                metadata={"scope": revoked.scope},
                ip_hash=ip_hash,
            )
            owners, institution_name = await self._owners(s, ctx.institution_id)
            staff_email = await self._staff_email(s, revoked.staff_user_id)
        await self._notify_quietly(owners, "revoked", institution_name, staff_email or "-", revoked.scope, now)

    async def list_grants(self, ctx: TenantPrincipal, *, limit: int, cursor: str | None) -> Page[GrantView]:
        name = f"support-grants/{ctx.institution_public_id}"
        after = None
        if cursor is not None:
            after = self._cursors.decode(name, cursor)
            if after is None:
                raise ProblemError(400, "invalid_request")
        now = self._clock()
        query = select(SupportAccessGrant).where(SupportAccessGrant.institution_id == ctx.institution_id)
        if after is not None:
            query = query.where(
                or_(
                    SupportAccessGrant.created_at < after.at,
                    and_(SupportAccessGrant.created_at == after.at, SupportAccessGrant.id < after.id),
                )
            )
        query = query.order_by(SupportAccessGrant.created_at.desc(), SupportAccessGrant.id.desc()).limit(
            max(1, min(limit, MAX_PAGE)) + 1
        )
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            rows = list((await s.execute(query)).scalars())
            emails = {r.staff_user_id: await self._staff_email(s, r.staff_user_id) for r in rows}
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            next_cursor = self._cursors.encode(name, Position(items[-1].created_at, items[-1].id))
        return Page(
            [
                GrantView(
                    r.public_id,
                    emails.get(r.staff_user_id),
                    r.scope,
                    r.reason,
                    r.created_at,
                    r.expires_at,
                    r.revoked_at,
                    r.revoked_at is None and r.expires_at > now,
                )
                for r in items
            ],
            next_cursor,
        )

    # --- staff side ---------------------------------------------------------------------------

    async def my_grants(self, staff: Actor) -> list[StaffGrantView]:
        now = self._clock()
        async with user_session(self._db, staff.user_id) as s:
            rows = (
                await s.execute(
                    select(
                        SupportAccessGrant.public_id,
                        SupportAccessGrant.scope,
                        SupportAccessGrant.expires_at,
                        Institution.public_id.label("institution_public_id"),
                        Institution.name,
                    )
                    .join(Institution, Institution.id == SupportAccessGrant.institution_id)
                    .where(
                        SupportAccessGrant.staff_user_id == staff.user_id,
                        SupportAccessGrant.revoked_at.is_(None),
                        SupportAccessGrant.expires_at > now,
                    )
                    .order_by(SupportAccessGrant.expires_at)
                )
            ).all()
        return [StaffGrantView(r.public_id, r.institution_public_id, r.name, r.scope, r.expires_at) for r in rows]

    @asynccontextmanager
    async def open_support_session(
        self, staff: Actor, institution_public_id: str, scope: str, resource: str, *, ip_hash: str | None
    ) -> AsyncIterator[SupportContext]:
        """A tenant transaction for staff, only under a valid grant covering `scope`; 404 otherwise."""
        if scope not in SUPPORT_SCOPES:
            raise ValueError("unknown support scope")
        institution_id = await self._institution_id(staff, institution_public_id)
        grant = await self._valid_grant(staff, institution_id, scope)
        if grant is None:
            raise ProblemError(404, "not_found")
        await self._notify_access_if_due(grant, institution_id, staff)
        async with tenant_session(self._db, institution_id, user_id=staff.user_id) as s:
            # Lock order as on the owner side (institution row, then grant): a revocation either
            # committed first and is seen here, or waits until this read is over.
            await s.execute(select(Institution.id).where(Institution.id == institution_id).with_for_update(read=True))
            locked = await self._grant_row(s, staff, institution_id, scope, lock=True)
            if locked is None:
                raise ProblemError(404, "not_found")
            await audit_record(
                s,
                institution_id=institution_id,
                actor_type="staff",
                actor_id=staff.public_id,
                action="support.accessed",
                target=locked.public_id,
                metadata={"scope": locked.scope, "resource": resource},
                ip_hash=ip_hash,
            )
            yield SupportContext(s, institution_id, locked.public_id, locked.scope)

    # --- helpers ------------------------------------------------------------------------------------

    async def _institution_id(self, staff: Actor, institution_public_id: str) -> uuid.UUID:
        if not is_public_id(institution_public_id, "inst"):
            raise ProblemError(404, "not_found")
        async with user_session(self._db, staff.user_id) as s:
            found = (
                await s.execute(select(Institution.id).where(Institution.public_id == institution_public_id))
            ).scalar_one_or_none()
        if found is None or found == PLATFORM_INSTITUTION_ID:
            raise ProblemError(404, "not_found")
        return found

    async def _grant_row(self, s: AsyncSession, staff: Actor, institution_id: uuid.UUID, scope: str, *, lock: bool):
        now = self._clock()
        scopes = ("content",) if scope == "content" else ("metadata", "content")
        query = (
            select(SupportAccessGrant)
            .where(
                SupportAccessGrant.institution_id == institution_id,
                SupportAccessGrant.staff_user_id == staff.user_id,
                SupportAccessGrant.revoked_at.is_(None),
                SupportAccessGrant.expires_at > now,
                SupportAccessGrant.scope.in_(scopes),
            )
            .order_by(SupportAccessGrant.expires_at.desc())
            .limit(1)
        )
        if lock:
            query = query.with_for_update(read=True)
        return (await s.execute(query)).scalar_one_or_none()

    async def _valid_grant(self, staff: Actor, institution_id: uuid.UUID, scope: str):
        async with tenant_session(self._db, institution_id, user_id=staff.user_id) as s:
            return await self._grant_row(s, staff, institution_id, scope, lock=False)

    async def _lock_as_owner(self, s: AsyncSession, ctx: TenantPrincipal) -> None:
        status = (
            await s.execute(select(Institution.status).where(Institution.id == ctx.institution_id).with_for_update())
        ).scalar_one_or_none()
        if status != "active":
            raise ProblemError(403, "forbidden")
        own = (
            await s.execute(
                select(Membership.role).where(
                    Membership.institution_id == ctx.institution_id, Membership.user_id == ctx.user_id
                )
            )
        ).scalar_one_or_none()
        if own != "owner":
            raise ProblemError(403, "forbidden")

    @staticmethod
    async def _owners(s: AsyncSession, institution_id: uuid.UUID) -> tuple[list[str], str]:
        owners = (
            await s.execute(
                select(User.email)
                .join(Membership, Membership.user_id == User.id)
                .where(Membership.institution_id == institution_id, Membership.role == "owner")
            )
        ).scalars()
        name = (await s.execute(select(Institution.name).where(Institution.id == institution_id))).scalar_one()
        return list(owners), name

    @staticmethod
    async def _staff_email(s: AsyncSession, staff_user_id: uuid.UUID | None) -> str | None:
        """Staff are not members, so owners read the address through the narrow definer."""
        if staff_user_id is None:
            return None
        return (await s.execute(_STAFF_EMAIL, {"staff": staff_user_id})).scalar_one_or_none()

    async def _notify_quietly(self, owners: list[str], event: str, institution: str, staff: str, scope: str, at: datetime) -> None:
        """Grant/revocation notices: best effort after the commit (the action itself is audited)."""
        if self._mailer is None:
            logger.warning("support_notice_skipped event=%s reason=no_mailer", event)
            return
        for owner in owners:
            try:
                await self._mailer.send(
                    support_message(to=owner, event=event, institution_name=institution, staff_email=staff, scope=scope, at=at)
                )
            except ProviderError as exc:
                logger.error("support_notice_failed event=%s kind=%s", event, exc.kind.value)

    async def _notify_access_if_due(self, grant, institution_id: uuid.UUID, staff: Actor) -> None:
        """At most once an hour per grant; a due notice that cannot be sent refuses the access."""
        key = NOTICE_KEY_PREFIX + grant.public_id
        due = await call_redis(
            "support_notice", self._redis.set(key, "1", nx=True, px=int(NOTICE_INTERVAL.total_seconds() * 1000))
        )
        if not due:
            return
        if self._mailer is None:
            await call_redis("support_notice", self._redis.delete(key))
            logger.error("support_access_refused reason=no_mailer grant=%s", grant.public_id)
            raise ProblemError(503, "service_degraded")
        try:
            async with tenant_session(self._db, institution_id, user_id=staff.user_id) as s:
                owners, name = await self._owners(s, institution_id)
                staff_email = (await s.execute(select(User.email).where(User.id == staff.user_id))).scalar_one_or_none()
            for owner in owners:
                await self._mailer.send(
                    support_message(
                        to=owner,
                        event="accessed",
                        institution_name=name,
                        staff_email=staff_email or staff.public_id or "-",
                        scope=grant.scope,
                        at=self._clock(),
                    )
                )
        except ProviderError:
            await call_redis("support_notice", self._redis.delete(key))
            logger.error("support_access_refused reason=notice_failed grant=%s", grant.public_id)
            raise ProblemError(503, "service_degraded") from None


@dataclass(frozen=True)
class SupportMemberView:
    public_id: str
    email: str
    role: str
    joined_at: datetime


async def support_members(service: SupportService, staff: Actor, institution_public_id: str, *, ip_hash: str | None) -> list[SupportMemberView]:
    """The members of an institution, for staff holding a metadata (or content) grant."""
    async with service.open_support_session(staff, institution_public_id, "metadata", "members", ip_hash=ip_hash) as ctx:
        rows = (
            await ctx.session.execute(
                select(User.public_id, User.email, Membership.role, Membership.created_at)
                .join(User, User.id == Membership.user_id)
                .where(Membership.institution_id == ctx.institution_id)
                .order_by(Membership.created_at, Membership.id)
                .limit(MAX_PAGE * 10)
            )
        ).all()
    return [SupportMemberView(r.public_id, r.email, r.role, r.created_at) for r in rows]
