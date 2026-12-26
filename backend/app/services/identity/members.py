"""Institution membership: which institution a panel request acts on, roles, members (SEC-002, SEC-049).

- `resolve` reads the caller's membership of the institution named in the
  path, on every request: a lowered role takes effect on the next request.
- Every change to members serializes on the institution row (`FOR UPDATE`),
  re-reads the actor's own role inside that transaction, and counts owners
  only after the lock is held (a fresh READ COMMITTED snapshot), so two
  concurrent demotions can never leave the institution without an owner.
- Ids are public ids (`usr_…`, `inv_…`); anything not in this institution is 404.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Generic, TypeVar
from datetime import datetime

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session, user_session
from app.errors import ProblemError
from app.ids import is_public_id
from app.security.cursor import CursorCodec, Position
from app.models import Institution, Invite, Membership, User
from app.models.identity import MEMBER_ROLES
from app.services.audit.chain import record as audit_record
from app.services.auth.sessions import SessionPrincipal
from app.services.identity.domains import normalize_email
from app.services.identity.invites import Actor


T = TypeVar("T")


@dataclass(frozen=True)
class TenantPrincipal:
    """The caller of a tenant-scoped panel request: session, institution, role (from the DB)."""

    session: SessionPrincipal
    user_id: uuid.UUID
    user_public_id: str
    institution_id: uuid.UUID
    institution_public_id: str
    role: str

    @property
    def actor(self) -> Actor:
        return Actor(self.user_id, self.user_public_id, "user")


@dataclass(frozen=True)
class MyInstitution:
    public_id: str
    name: str
    status: str
    role: str


@dataclass(frozen=True)
class MemberView:
    public_id: str
    email: str
    role: str
    joined_at: datetime
    totp_enabled: bool


@dataclass(frozen=True)
class OpenInvite:
    public_id: str
    email: str
    role: str
    expires_at: datetime


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


MAX_PAGE = 100


@dataclass(frozen=True)
class Page(Generic[T]):
    items: list[T]
    next_cursor: str | None


def _paged(query, at_column, id_column, after: Position | None, limit: int, *, newest: bool = False):
    """Oldest first (or newest first); keyset pagination on (created_at, id) (API-006)."""
    if newest:
        if after is not None:
            query = query.where(or_(at_column < after.at, and_(at_column == after.at, id_column < after.id)))
        return query.order_by(at_column.desc(), id_column.desc()).limit(max(1, min(limit, MAX_PAGE)) + 1)
    if after is not None:
        query = query.where(or_(at_column > after.at, and_(at_column == after.at, id_column > after.id)))
    return query.order_by(at_column, id_column).limit(max(1, min(limit, MAX_PAGE)) + 1)


class MemberService:
    def __init__(self, db: Database, cursors: CursorCodec, clock: Clock) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock

    # --- context -----------------------------------------------------------------------

    async def my_institutions(
        self, principal: SessionPrincipal, *, limit: int, cursor: str | None
    ) -> Page[MyInstitution]:
        after = self._after("institutions/mine", cursor)
        query = (
            select(Institution.id, Institution.created_at, Institution.public_id, Institution.name, Institution.status, Membership.role)
            .join(Membership, Membership.institution_id == Institution.id)
            .where(Membership.user_id == principal.user_id)
        )
        query = _paged(query, Institution.created_at, Institution.id, after, limit)
        async with user_session(self._db, principal.user_id) as s:
            rows = (await s.execute(query)).all()
        return self._page(
            "institutions/mine", rows, limit, lambda r: MyInstitution(r.public_id, r.name, r.status, r.role)
        )

    async def resolve(
        self, principal: SessionPrincipal, institution_public_id: str, *, allow_ended: bool = False
    ) -> TenantPrincipal:
        """The caller's membership of that institution; 404 if none, 403 if it is not active.
        `allow_ended`: an ended institution whose data is not deleted yet passes too (its
        owners' export, SEC-135); nothing else ever sees an ended institution."""
        if not is_public_id(institution_public_id, "inst"):
            raise _not_found()
        async with user_session(self._db, principal.user_id) as s:
            row = (
                await s.execute(
                    select(
                        Institution.id,
                        Institution.status,
                        Institution.data_deleted_at,
                        Membership.role,
                        User.public_id.label("user_public_id"),
                    )
                    .join(Membership, Membership.institution_id == Institution.id)
                    .join(User, User.id == Membership.user_id)
                    .where(Membership.user_id == principal.user_id, Institution.public_id == institution_public_id)
                )
            ).first()
        if row is None:
            raise _not_found()
        exporting = allow_ended and row.status == "ended" and row.data_deleted_at is None
        if row.status != "active" and not exporting:
            raise ProblemError(403, "forbidden")
        return TenantPrincipal(
            principal, principal.user_id, row.user_public_id, row.id, institution_public_id, row.role
        )

    # --- reads ---------------------------------------------------------------------------

    def _after(self, list_name: str, cursor: str | None) -> Position | None:
        if cursor is None:
            return None
        after = self._cursors.decode(list_name, cursor)
        if after is None:
            raise ProblemError(400, "invalid_request")
        return after

    def _page(self, list_name: str, rows, limit: int, view) -> Page:
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            last = items[-1]
            next_cursor = self._cursors.encode(list_name, Position(last.created_at, last.id))
        return Page([view(r) for r in items], next_cursor)

    async def list_members(self, ctx: TenantPrincipal, *, limit: int, cursor: str | None) -> Page[MemberView]:
        name = f"members/{ctx.institution_public_id}"
        after = self._after(name, cursor)
        query = (
            select(
                Membership.id,
                Membership.created_at,
                User.public_id,
                User.email,
                Membership.role,
                User.totp_enabled_at,
            )
            .join(User, User.id == Membership.user_id)
            .where(Membership.institution_id == ctx.institution_id)
        )
        query = _paged(query, Membership.created_at, Membership.id, after, limit)
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            rows = (await s.execute(query)).all()
        return self._page(
            name, rows, limit, lambda r: MemberView(r.public_id, r.email, r.role, r.created_at, r.totp_enabled_at is not None)
        )

    async def list_invites(self, ctx: TenantPrincipal, *, limit: int, cursor: str | None) -> Page[OpenInvite]:
        name = f"invites/{ctx.institution_public_id}"
        after = self._after(name, cursor)
        now = self._clock()
        query = select(
            Invite.id, Invite.created_at, Invite.public_id, Invite.email, Invite.role, Invite.expires_at
        ).where(Invite.institution_id == ctx.institution_id, Invite.used_at.is_(None), Invite.expires_at > now)
        query = _paged(query, Invite.created_at, Invite.id, after, limit)
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            rows = (await s.execute(query)).all()
        return self._page(name, rows, limit, lambda r: OpenInvite(r.public_id, r.email, r.role, r.expires_at))

    # --- changes -----------------------------------------------------------------------------

    async def _lock(self, s: AsyncSession, ctx: TenantPrincipal) -> None:
        """Serialize member changes of the institution and re-check the actor is still an owner."""
        locked = (
            await s.execute(
                select(Institution.status).where(Institution.id == ctx.institution_id).with_for_update()
            )
        ).scalar_one_or_none()
        if locked is None:
            raise _not_found()
        if locked != "active":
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
    async def _member(s: AsyncSession, ctx: TenantPrincipal, member_public_id: str):
        if not is_public_id(member_public_id, "usr"):
            raise _not_found()
        row = (
            await s.execute(
                select(Membership.id, Membership.role, Membership.created_at, User.id.label("user_id"), User.email, User.totp_enabled_at)
                .join(User, User.id == Membership.user_id)
                .where(Membership.institution_id == ctx.institution_id, User.public_id == member_public_id)
            )
        ).first()
        if row is None:
            raise _not_found()
        return row

    @staticmethod
    async def _drop_invites_of(s: AsyncSession, ctx: TenantPrincipal, member) -> int:
        """A member who loses the owner role (or leaves) loses their open invites too: otherwise
        an owner invite sent to a second address of their own would hand the role back."""
        dropped = await s.execute(
            delete(Invite)
            .where(
                Invite.institution_id == ctx.institution_id,
                Invite.invited_by == member.user_id,
                Invite.used_at.is_(None),
            )
            .returning(Invite.id)
        )
        return len(dropped.all())

    @staticmethod
    async def _owner_count(s: AsyncSession, institution_id: uuid.UUID) -> int:
        return (
            await s.execute(
                select(func.count())
                .select_from(Membership)
                .where(Membership.institution_id == institution_id, Membership.role == "owner")
            )
        ).scalar_one()

    async def change_role(self, ctx: TenantPrincipal, member_public_id: str, role: str, *, ip_hash: str | None) -> MemberView:
        if role not in MEMBER_ROLES:
            raise ProblemError(400, "invalid_request")
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await self._lock(s, ctx)
            member = await self._member(s, ctx, member_public_id)
            if member.role != role:
                if member.role == "owner" and await self._owner_count(s, ctx.institution_id) <= 1:
                    raise ProblemError(409, "last_owner")
                await s.execute(
                    update(Membership).where(Membership.id == member.id).values(role=role, updated_at=now)
                )
                dropped = await self._drop_invites_of(s, ctx, member) if member.role == "owner" else 0
                await audit_record(
                    s,
                    institution_id=ctx.institution_id,
                    actor_type="user",
                    actor_id=ctx.user_public_id,
                    action="member.role_changed",
                    target=member_public_id,
                    metadata={"from": member.role, "to": role, "invites_revoked": dropped},
                    ip_hash=ip_hash,
                )
        return MemberView(member_public_id, member.email, role, member.created_at, member.totp_enabled_at is not None)

    async def remove(self, ctx: TenantPrincipal, member_public_id: str, confirm_email: str, *, ip_hash: str | None) -> None:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await self._lock(s, ctx)
            member = await self._member(s, ctx, member_public_id)
            # API-061: the destructive action names its target; checked on the server too.
            try:
                typed = normalize_email(confirm_email)
            except ValueError:
                raise ProblemError(400, "invalid_request") from None
            if typed.lower() != member.email.lower():
                raise ProblemError(400, "invalid_request")
            if member.role == "owner" and await self._owner_count(s, ctx.institution_id) <= 1:
                raise ProblemError(409, "last_owner")
            await s.execute(delete(Membership).where(Membership.id == member.id))
            dropped = await self._drop_invites_of(s, ctx, member)
            await audit_record(
                s,
                institution_id=ctx.institution_id,
                actor_type="user",
                actor_id=ctx.user_public_id,
                action="member.removed",
                target=member_public_id,
                metadata={"role": member.role, "invites_revoked": dropped},
                ip_hash=ip_hash,
            )

    async def revoke_invite(self, ctx: TenantPrincipal, invite_public_id: str, *, ip_hash: str | None) -> None:
        if not is_public_id(invite_public_id, "inv"):
            raise _not_found()
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await self._lock(s, ctx)
            removed = (
                await s.execute(
                    delete(Invite)
                    .where(
                        Invite.institution_id == ctx.institution_id,
                        Invite.public_id == invite_public_id,
                        Invite.used_at.is_(None),
                        Invite.expires_at > now,  # expired invites are already gone (as in the list)
                    )
                    .returning(Invite.role)
                )
            ).first()
            if removed is None:
                raise _not_found()
            await audit_record(
                s,
                institution_id=ctx.institution_id,
                actor_type="user",
                actor_id=ctx.user_public_id,
                action="invite.revoked",
                target=invite_public_id,
                metadata={"role": removed.role},
                ip_hash=ip_hash,
            )
