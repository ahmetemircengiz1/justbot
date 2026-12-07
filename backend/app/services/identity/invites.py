"""Invites: the only way into an institution (SEC-040, SEC-041).

- Tokens: 32 random bytes, stored as SHA-256, 72 h, single use. The link puts
  the token in the URL fragment, so browsers never send it to a server, a
  proxy log or a Referer; the panel POSTs it in the body.
- Every way an invite can be unusable (unknown, expired, used, institution
  not active, domain no longer allowed) answers the same 404.
- Accepting creates the account with its e-mail verified: the token reached
  the invitee only through that mailbox (decision record
  2026-12-07-platform-kapisi-ve-davetler). An existing account joins only
  from its own signed-in session, so no second password-checking path exists.
- Single use under races: the invite row is locked and the acceptance is a
  conditional `UPDATE ... WHERE used_at IS NULL`.

Never logged: tokens, links, addresses.
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session, unscoped_session, user_session
from app.errors import ProblemError
from app.i18n.mail import invite_message
from app.ids import public_id, uuid7
from app.models import Institution, Invite, Membership, User
from app.models.identity import MEMBER_ROLES
from app.providers.base import ProviderError
from app.providers.mailer import Mailer
from app.services.audit.chain import record as audit_record
from app.services.auth.passwords import PasswordPolicyError, PasswordService, check_policy
from app.services.auth.sessions import IssuedSession, SessionPrincipal, SessionService
from app.services.identity.domains import email_allowed, normalize_email
from app.services.limits import SlidingWindowLimiter

logger = logging.getLogger(__name__)

INVITE_TTL = timedelta(hours=72)
INVITE_WINDOW = timedelta(minutes=1)
_TOKEN_SHAPE = re.compile(r"[A-Za-z0-9_-]{43}")

_LOOKUP_INVITE = text(
    "SELECT invite_id, institution_id, email, role, expires_at, used_at FROM auth_lookup_invite(:digest)"
)
_LOOKUP_USER = text("SELECT user_id FROM auth_lookup_user(:email)")


def new_invite_token() -> tuple[str, bytes]:
    token = secrets.token_urlsafe(32)
    return token, hashlib.sha256(token.encode("ascii")).digest()


def invite_token_digest(token: object) -> bytes | None:
    """SHA-256 of a well-formed token; None for anything else (never raises)."""
    if not isinstance(token, str) or not _TOKEN_SHAPE.fullmatch(token):
        return None
    return hashlib.sha256(token.encode("ascii")).digest()


@dataclass(frozen=True)
class Actor:
    """Who creates an invite: platform staff (first owner only) or an institution member (#18)."""

    user_id: uuid.UUID | None  # None: the operator through manage.py
    public_id: str | None
    kind: str  # audit actor_type: "staff", "user" or "system"


@dataclass(frozen=True)
class CreatedInvite:
    public_id: str
    expires_at: datetime
    email: str


@dataclass(frozen=True)
class InvitePreview:
    institution_name: str
    email: str
    role: str
    expires_at: datetime
    account_exists: bool


@dataclass(frozen=True)
class _Resolved:
    invite_id: uuid.UUID
    institution_id: uuid.UUID
    institution_name: str
    email: str
    role: str
    expires_at: datetime


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


def invite_link(panel_origin: str, token: str) -> str:
    """The token goes in the fragment: browsers never send it to a server or in a Referer."""
    return f"{panel_origin}/invite#{token}"


@dataclass(frozen=True)
class StoredInvite:
    public_id: str
    expires_at: datetime
    token: str  # shown once: mailed, or printed to the operator by manage.py
    email: str
    institution_name: str


async def _is_owner(s: AsyncSession, institution_id: uuid.UUID, user_id: uuid.UUID | None) -> bool:
    role = (
        await s.execute(
            select(Membership.role).where(Membership.institution_id == institution_id, Membership.user_id == user_id)
        )
    ).scalar_one_or_none()
    return role == "owner"


async def _has_owner(s: AsyncSession, institution_id: uuid.UUID) -> bool:
    found = await s.execute(
        select(Membership.id).where(Membership.institution_id == institution_id, Membership.role == "owner").limit(1)
    )
    return found.first() is not None


@dataclass(frozen=True)
class _Checked:
    address: str
    institution_name: str


def _checked_address(email: str, role: str) -> str:
    if role not in MEMBER_ROLES:
        raise ProblemError(400, "invalid_request")
    try:
        return normalize_email(email)
    except ValueError:
        raise ProblemError(400, "invalid_request") from None


async def _check(
    s: AsyncSession, institution_id: uuid.UUID, address: str, *, first_owner_only: bool, lock: bool
) -> _Checked:
    """The rules for a new invite; with `lock`, under the institution row lock (serializes
    invites, suspension and domain changes of one institution)."""
    query = select(Institution.name, Institution.status, Institution.allowed_email_domains).where(
        Institution.id == institution_id
    )
    institution = (await s.execute(query.with_for_update() if lock else query)).first()
    if institution is None:
        raise _not_found()
    if institution.status != "active":
        raise ProblemError(409, "conflict")
    if not email_allowed(address, institution.allowed_email_domains):
        raise ProblemError(400, "invalid_request")
    if first_owner_only and await _has_owner(s, institution_id):
        raise ProblemError(409, "conflict")
    return _Checked(address, institution.name)


async def check_invite(
    db: Database, institution_id: uuid.UUID, email: str, role: str, actor: Actor, *, first_owner_only: bool
) -> _Checked:
    """Read-only pre-check, so a mail is sent only for an invite that will be stored."""
    address = _checked_address(email, role)
    async with tenant_session(db, institution_id, user_id=actor.user_id) as s:
        return await _check(s, institution_id, address, first_owner_only=first_owner_only, lock=False)


async def store_invite(
    db: Database,
    institution_id: uuid.UUID,
    email: str,
    role: str,
    actor: Actor,
    *,
    first_owner_only: bool,
    now: datetime,
    ip_hash: str | None,
    token: str | None = None,
) -> StoredInvite:
    """Check again under the institution lock and store an invite with its audit entry.

    Works for the app role (tenant policies) and for the maintenance role
    (manage.py). A new invite replaces any earlier unused one for the same
    address; with `first_owner_only` (platform staff) it replaces every open
    owner invite of the institution, so staff can never have two owners
    pending at once."""
    address = _checked_address(email, role)
    if token is None:
        token, digest = new_invite_token()
    else:
        digest = invite_token_digest(token)
        assert digest is not None
    invite_public_id = public_id("inv")
    expires_at = now + INVITE_TTL
    async with tenant_session(db, institution_id, user_id=actor.user_id) as s:
        checked = await _check(s, institution_id, address, first_owner_only=first_owner_only, lock=True)
        if actor.kind == "user" and not await _is_owner(s, institution_id, actor.user_id):
            # Re-checked under the institution lock: a demotion that raced the request wins.
            raise ProblemError(403, "forbidden")
        replaced = Invite.email == address
        if first_owner_only:
            replaced = or_(replaced, Invite.role == "owner")
        await s.execute(
            delete(Invite).where(Invite.institution_id == institution_id, Invite.used_at.is_(None), replaced)
        )
        s.add(
            Invite(
                id=uuid7(),
                public_id=invite_public_id,
                institution_id=institution_id,
                email=address,
                role=role,
                token_hash=digest,
                invited_by=actor.user_id,
                created_at=now,
                expires_at=expires_at,
            )
        )
        await s.flush()
        await audit_record(
            s,
            institution_id=institution_id,
            actor_type=actor.kind,
            actor_id=actor.public_id,
            action="invite.created",
            target=invite_public_id,
            metadata={"role": role},
            ip_hash=ip_hash,
        )
        return StoredInvite(invite_public_id, expires_at, token, address, checked.institution_name)


class InviteService:
    def __init__(
        self,
        db: Database,
        passwords: PasswordService,
        sessions: SessionService,
        limiter: SlidingWindowLimiter,
        mailer: Mailer | None,
        *,
        panel_origin: str,
        ip_limit_per_minute: int,
        clock: Clock,
    ) -> None:
        self._db = db
        self._passwords = passwords
        self._sessions = sessions
        self._limiter = limiter
        self._mailer = mailer
        self._panel_origin = panel_origin
        self._ip_limit = ip_limit_per_minute
        self._clock = clock

    # --- creation ------------------------------------------------------------------

    def link(self, token: str) -> str:
        return invite_link(self._panel_origin, token)

    async def create(
        self,
        institution_id: uuid.UUID,
        email: str,
        role: str,
        actor: Actor,
        *,
        first_owner_only: bool,
        ip: str | None,
    ) -> CreatedInvite:
        """Store an invite and mail its link. `first_owner_only`: the platform-staff rule
        that staff may only seat the first owner of an institution."""
        if self._mailer is None:
            logger.error("invite_refused_without_mailer")
            raise ProblemError(503, "service_degraded")
        # Order: check, mail, then store under the lock. A failed mail changes nothing (an
        # earlier link keeps working); a rule that changed in between makes the store refuse
        # and the mailed link answer 404. No transaction is held while the mail server answers.
        checked = await check_invite(
            self._db, institution_id, email, role, actor, first_owner_only=first_owner_only
        )
        now = self._clock()
        token, _ = new_invite_token()
        message = invite_message(
            to=checked.address,
            institution_name=checked.institution_name,
            role=role,
            link=self.link(token),
            expires_at=now + INVITE_TTL,
        )
        try:
            await self._mailer.send(message)
        except ProviderError as exc:
            logger.error("invite_mail_failed kind=%s", exc.kind.value)
            raise ProblemError(503, "service_degraded") from None
        stored = await store_invite(
            self._db,
            institution_id,
            email,
            role,
            actor,
            first_owner_only=first_owner_only,
            now=now,
            ip_hash=self._sessions.ip_key(ip),
            token=token,
        )
        return CreatedInvite(stored.public_id, stored.expires_at, stored.email)

    # --- acceptance -------------------------------------------------------------------

    async def _throttle(self, ip: str | None) -> None:
        ip_key = self._sessions.ip_key(ip)
        if ip_key is None:
            logger.error("invite_refused_without_client_ip")
            raise ProblemError(503, "service_degraded")
        decision = await self._limiter.hit(f"invite:ip:{ip_key}", limit=self._ip_limit, window=INVITE_WINDOW)
        if not decision.allowed:
            raise ProblemError(429, "rate_limited", decision.headers())

    async def _resolve(self, token: str, ip: str | None) -> _Resolved:
        await self._throttle(ip)
        digest = invite_token_digest(token)
        if digest is None:
            raise _not_found()
        now = self._clock()
        async with unscoped_session(self._db) as s:
            found = (await s.execute(_LOOKUP_INVITE, {"digest": digest})).first()
        if found is None or found.used_at is not None or found.expires_at <= now:
            raise _not_found()
        async with tenant_session(self._db, found.institution_id) as s:
            institution = (
                await s.execute(
                    select(Institution.name, Institution.status, Institution.allowed_email_domains).where(
                        Institution.id == found.institution_id
                    )
                )
            ).first()
        if (
            institution is None
            or institution.status != "active"
            or not email_allowed(found.email, institution.allowed_email_domains)
        ):
            raise _not_found()
        return _Resolved(found.invite_id, found.institution_id, institution.name, found.email, found.role, found.expires_at)

    async def _account_exists(self, email: str) -> bool:
        async with unscoped_session(self._db) as s:
            return (await s.execute(_LOOKUP_USER, {"email": email})).first() is not None

    async def preview(self, token: str, ip: str | None) -> InvitePreview:
        """What the panel shows before acceptance: whose invite, and whether to set a password or sign in."""
        invite = await self._resolve(token, ip)
        return InvitePreview(
            invite.institution_name, invite.email, invite.role, invite.expires_at, await self._account_exists(invite.email)
        )

    async def accept_new_account(
        self, token: str, password: str, *, ip: str | None, user_agent: str | None
    ) -> IssuedSession:
        """Create the account, its membership and a session that must enrol TOTP next."""
        invite = await self._resolve(token, ip)
        if await self._account_exists(invite.email):
            raise ProblemError(409, "conflict")  # sign in, then join
        try:
            check_policy(password)
        except PasswordPolicyError as exc:
            raise ProblemError(400, exc.violation.value) from None
        password_hash = await self._passwords.hash(password)
        now = self._clock()
        user_id = uuid7()
        user_public_id = public_id("usr")
        try:
            async with tenant_session(self._db, invite.institution_id, user_id=user_id) as s:
                invite_public_id = await self._claim_invite(s, invite, now)
                s.add(
                    User(
                        id=user_id,
                        public_id=user_public_id,
                        email=invite.email,
                        password_hash=password_hash,
                        email_verified_at=now,
                        status="active",
                        created_at=now,
                        updated_at=now,
                    )
                )
                await s.flush()
                s.add(
                    Membership(
                        id=uuid7(),
                        institution_id=invite.institution_id,
                        user_id=user_id,
                        role=invite.role,
                        created_at=now,
                        updated_at=now,
                    )
                )
                await s.flush()
                await self._audit_accepted(s, invite, user_public_id, invite_public_id, ip, new_account=True)
        except IntegrityError:
            # The address got an account in between (another invite accepted concurrently).
            raise ProblemError(409, "conflict") from None
        return await self._sessions.start(user_id, ip=ip, user_agent=user_agent, mfa_verified=False)

    async def join(self, principal: SessionPrincipal, token: str, *, ip: str | None) -> None:
        """An existing, fully signed-in account accepts an invite addressed to it."""
        invite = await self._resolve(token, ip)
        now = self._clock()
        async with user_session(self._db, principal.user_id) as s:
            me = (await s.execute(select(User.email, User.public_id).where(User.id == principal.user_id))).one()
        if me.email.lower() != invite.email.lower():
            raise _not_found()
        try:
            async with tenant_session(self._db, invite.institution_id, user_id=principal.user_id) as s:
                member = await s.execute(
                    select(Membership.id).where(
                        Membership.institution_id == invite.institution_id, Membership.user_id == principal.user_id
                    )
                )
                if member.first() is not None:
                    raise ProblemError(409, "conflict")
                invite_public_id = await self._claim_invite(s, invite, now)
                s.add(
                    Membership(
                        id=uuid7(),
                        institution_id=invite.institution_id,
                        user_id=principal.user_id,
                        role=invite.role,
                        created_at=now,
                        updated_at=now,
                    )
                )
                await s.flush()
                await self._audit_accepted(s, invite, me.public_id, invite_public_id, ip, new_account=False)
        except IntegrityError:
            raise ProblemError(409, "conflict") from None

    async def _claim_invite(self, s: AsyncSession, invite: _Resolved, now: datetime) -> str:
        """Mark the invite used if it still is usable; 404 if a racing acceptance won, or if the
        institution was suspended or the domain removed since `_resolve` (the share lock makes a
        concurrent suspension or domain change wait for this transaction, or this one for it)."""
        institution = (
            await s.execute(
                select(Institution.status, Institution.allowed_email_domains)
                .where(Institution.id == invite.institution_id)
                .with_for_update(read=True)
            )
        ).first()
        if (
            institution is None
            or institution.status != "active"
            or not email_allowed(invite.email, institution.allowed_email_domains)
        ):
            raise _not_found()
        claimed = (
            await s.execute(
                update(Invite)
                .where(Invite.id == invite.invite_id, Invite.used_at.is_(None), Invite.expires_at > now)
                .values(used_at=now)
                .returning(Invite.public_id)
            )
        ).first()
        if claimed is None:
            raise _not_found()
        return claimed.public_id

    async def _audit_accepted(
        self, s: AsyncSession, invite: _Resolved, user_public_id: str, invite_public_id: str, ip: str | None, *, new_account: bool
    ) -> None:
        await audit_record(
            s,
            institution_id=invite.institution_id,
            actor_type="user",
            actor_id=user_public_id,
            action="invite.accepted",
            target=invite_public_id,
            metadata={"role": invite.role, "new_account": new_account},
            ip_hash=self._sessions.ip_key(ip),
        )
