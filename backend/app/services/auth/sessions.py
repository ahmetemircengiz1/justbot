"""Panel sessions: issue, authenticate, rotate, list and revoke (SEC-046, SEC-048).

A login opens a session *family*. Every refresh token is one `user_sessions`
row; refreshing marks the presented row rotated and inserts the next row of
the same family. The family's head is its only row that is neither rotated
nor revoked. Presenting a rotated token again is treated as theft: the whole
family is revoked (reuse detection).

Access tokens name a family; each request re-reads the head row, so logout,
"log out everywhere" and reuse detection take effect immediately, not after
the 15-minute access lifetime. All times come from the injected clock.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.config import Settings
from app.db import Database, unscoped_session, user_session
from app.ids import public_id, uuid7
from app.models import User, UserSession
from app.security.keys import ACCESS_TOKEN_PURPOSE, IP_HASH_PURPOSE, IpHasher, derive_key, resolve_session_secret
from app.services.auth.tokens import AccessClaims, AccessTokenCodec, new_refresh_token, refresh_token_digest

logger = logging.getLogger(__name__)

ACCESS_TTL = timedelta(minutes=15)
ABSOLUTE_TTL = timedelta(days=14)
IDLE_TTL = timedelta(hours=12)
# last_used_at is written at most this often by plain requests; idle checks stay exact to this granularity.
TOUCH_INTERVAL = timedelta(seconds=60)
USER_AGENT_MAX = 256

_LOOKUP_REFRESH = text(
    "SELECT session_id, user_id, family_id, expires_at, last_used_at, rotated_at, revoked_at"
    " FROM auth_lookup_refresh(:digest)"
)


@dataclass(frozen=True)
class IssuedSession:
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime
    family_public_id: str


@dataclass(frozen=True)
class SessionPrincipal:
    """The caller of a panel request, resolved from the database head row."""

    user_id: uuid.UUID
    family_id: uuid.UUID
    family_public_id: str
    session_id: uuid.UUID
    mfa_verified_at: datetime | None


@dataclass(frozen=True)
class SessionInfo:
    public_id: str
    started_at: datetime
    last_used_at: datetime
    expires_at: datetime
    user_agent: str | None
    current: bool


def clean_user_agent(raw: str | None) -> str | None:
    """Printable, bounded user agent for display; never used for decisions."""
    if not raw:
        return None
    cleaned = "".join(c for c in raw if c.isprintable())[:USER_AGENT_MAX].strip()
    return cleaned or None


class SessionService:
    def __init__(self, db: Database, codec: AccessTokenCodec, ip_hasher: Callable[[str | None], str | None], clock: Clock) -> None:
        self._db = db
        self._codec = codec
        self._ip_hash = ip_hasher
        self._clock = clock

    @classmethod
    def from_settings(cls, settings: Settings, db: Database, clock: Clock) -> SessionService:
        return cls.from_secret(resolve_session_secret(settings), db, clock)

    @classmethod
    def from_secret(cls, secret: str, db: Database, clock: Clock) -> SessionService:
        return cls(
            db,
            AccessTokenCodec(derive_key(secret, ACCESS_TOKEN_PURPOSE)),
            IpHasher(derive_key(secret, IP_HASH_PURPOSE)),
            clock,
        )

    def ip_key(self, ip: str | None) -> str | None:
        """Keyed hash of a client IP for limiter keys; never the raw address. None without an IP."""
        return self._ip_hash(ip)

    def _issue_access(self, user_id: uuid.UUID, family_id: uuid.UUID, now: datetime, family_expires: datetime) -> tuple[str, datetime]:
        expires = min(now + ACCESS_TTL, family_expires)
        return self._codec.encode(AccessClaims(user_id, family_id, now, expires)), expires

    def _alive(self, row_expires: datetime, last_used: datetime, now: datetime) -> bool:
        return row_expires > now and last_used > now - IDLE_TTL

    async def start(
        self, user_id: uuid.UUID, *, ip: str | None, user_agent: str | None, mfa_verified: bool = False
    ) -> IssuedSession:
        """Open a new family after a successful login (the login flow checks credentials)."""
        now = self._clock()
        family_id = uuid7()
        family_public_id = public_id("ses")
        refresh, digest = new_refresh_token()
        expires = now + ABSOLUTE_TTL
        async with user_session(self._db, user_id) as s:
            s.add(
                UserSession(
                    id=uuid7(),
                    user_id=user_id,
                    family_id=family_id,
                    family_public_id=family_public_id,
                    refresh_token_hash=digest,
                    created_at=now,
                    last_used_at=now,
                    expires_at=expires,
                    mfa_verified_at=now if mfa_verified else None,
                    ip_hash=self._ip_hash(ip),
                    user_agent=clean_user_agent(user_agent),
                )
            )
        access, access_expires = self._issue_access(user_id, family_id, now, expires)
        return IssuedSession(access, access_expires, refresh, expires, family_public_id)

    async def authenticate(self, access_token: str | None) -> SessionPrincipal | None:
        now = self._clock()
        claims = self._codec.decode(access_token, now=now)
        if claims is None:
            return None
        async with user_session(self._db, claims.user_id) as s:
            head = (
                await s.execute(
                    select(UserSession).where(
                        UserSession.user_id == claims.user_id,
                        UserSession.family_id == claims.family_id,
                        UserSession.rotated_at.is_(None),
                        UserSession.revoked_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if head is None or not self._alive(head.expires_at, head.last_used_at, now):
                return None
            if not await _user_active(s, claims.user_id):
                return None
            if now - head.last_used_at >= TOUCH_INTERVAL:
                await s.execute(
                    update(UserSession).where(UserSession.id == head.id).values(last_used_at=now)
                )
            return SessionPrincipal(claims.user_id, head.family_id, head.family_public_id, head.id, head.mfa_verified_at)

    async def refresh(self, refresh_token: str | None, *, ip: str | None, user_agent: str | None) -> IssuedSession | None:
        """Rotate a refresh token. None means the caller must log in again."""
        now = self._clock()
        digest = refresh_token_digest(refresh_token)
        if digest is None:
            return None
        async with unscoped_session(self._db) as s:
            found = (await s.execute(_LOOKUP_REFRESH, {"digest": digest})).first()
        if found is None or found.revoked_at is not None:
            return None
        if found.rotated_at is not None:
            await self._revoke_on_reuse(found.user_id, found.family_id, now)
            return None
        if not self._alive(found.expires_at, found.last_used_at, now):
            return None
        next_refresh, next_digest = new_refresh_token()
        async with user_session(self._db, found.user_id) as s:
            # Checked before anything is written: a disabled user's refresh changes nothing
            # (whoever disabled the account owns revoking its sessions).
            if not await _user_active(s, found.user_id):
                return None
            # Conditional update: of two concurrent refreshes with one token, only one wins;
            # the loser falls through to reuse handling, as a replayed token would.
            rotated = (
                await s.execute(
                    update(UserSession)
                    .where(
                        UserSession.id == found.session_id,
                        UserSession.rotated_at.is_(None),
                        UserSession.revoked_at.is_(None),
                    )
                    .values(rotated_at=now, last_used_at=now)
                    .returning(UserSession.family_public_id, UserSession.mfa_verified_at)
                )
            ).first()
            if rotated is None:
                # Lost a race. Only a concurrent rotation is reuse; a concurrent logout is not.
                state = (
                    await s.execute(select(UserSession.rotated_at).where(UserSession.id == found.session_id))
                ).first()
                if state is not None and state.rotated_at is not None:
                    await _revoke_family(s, found.family_id, now, "reuse_detected")
                    logger.warning("session_refresh_reuse_detected family_id=%s", found.family_id)
                return None
            s.add(
                UserSession(
                    id=uuid7(),
                    user_id=found.user_id,
                    family_id=found.family_id,
                    family_public_id=rotated.family_public_id,
                    refresh_token_hash=next_digest,
                    created_at=now,
                    last_used_at=now,
                    expires_at=found.expires_at,
                    mfa_verified_at=rotated.mfa_verified_at,
                    ip_hash=self._ip_hash(ip),
                    user_agent=clean_user_agent(user_agent),
                )
            )
        access, access_expires = self._issue_access(found.user_id, found.family_id, now, found.expires_at)
        return IssuedSession(access, access_expires, next_refresh, found.expires_at, rotated.family_public_id)

    async def mark_mfa_verified(self, s: AsyncSession, principal: SessionPrincipal, now: datetime) -> None:
        """Record a passed MFA check on the caller's family head, inside the caller's transaction.

        Race with a refresh: the first statement locks the family's live rows and
        waits for a refresh that holds the head. Under READ COMMITTED the UPDATE
        that follows takes a fresh snapshot, so it also sees a head that refresh
        inserted meanwhile. If this lock is taken first, the refresh's own UPDATE
        waits and its RETURNING then reads the stamped value it copies forward.
        """
        family = (
            UserSession.user_id == principal.user_id,
            UserSession.family_id == principal.family_id,
            UserSession.revoked_at.is_(None),
        )
        await s.execute(select(UserSession.id).where(*family).with_for_update())
        await s.execute(
            update(UserSession).where(*family, UserSession.rotated_at.is_(None)).values(mfa_verified_at=now)
        )

    async def _revoke_on_reuse(self, user_id: uuid.UUID, family_id: uuid.UUID, now: datetime) -> None:
        async with user_session(self._db, user_id) as s:
            await _revoke_family(s, family_id, now, "reuse_detected")
        logger.warning("session_refresh_reuse_detected family_id=%s", family_id)

    async def list_sessions(self, principal: SessionPrincipal) -> list[SessionInfo]:
        """The caller's live families, newest activity first (SEC-048)."""
        now = self._clock()
        started = (
            select(UserSession.family_id, func.min(UserSession.created_at).label("started_at"))
            .group_by(UserSession.family_id)
            .subquery()
        )
        async with user_session(self._db, principal.user_id) as s:
            rows = (
                await s.execute(
                    select(UserSession, started.c.started_at)
                    .join(started, started.c.family_id == UserSession.family_id)
                    .where(
                        UserSession.user_id == principal.user_id,
                        UserSession.rotated_at.is_(None),
                        UserSession.revoked_at.is_(None),
                        UserSession.expires_at > now,
                        UserSession.last_used_at > now - IDLE_TTL,
                    )
                    .order_by(UserSession.last_used_at.desc(), UserSession.id.desc())
                )
            ).all()
        return [
            SessionInfo(
                public_id=row.family_public_id,
                started_at=started_at,
                last_used_at=row.last_used_at,
                expires_at=row.expires_at,
                user_agent=row.user_agent,
                current=row.family_id == principal.family_id,
            )
            for row, started_at in rows
        ]

    async def revoke(self, principal: SessionPrincipal, family_public_id: str, reason: str = "logout") -> bool:
        """Revoke one of the caller's live families (the ones `list_sessions` shows);
        False if it is not theirs or no longer live, and nothing is written then."""
        now = self._clock()
        async with user_session(self._db, principal.user_id) as s:
            family_id = (
                await s.execute(
                    select(UserSession.family_id).where(
                        UserSession.user_id == principal.user_id,
                        UserSession.family_public_id == family_public_id,
                        UserSession.rotated_at.is_(None),
                        UserSession.revoked_at.is_(None),
                        UserSession.expires_at > now,
                        UserSession.last_used_at > now - IDLE_TTL,
                    )
                )
            ).scalar_one_or_none()
            if family_id is None:
                return False
            await _revoke_family(s, family_id, now, reason)
            return True

    async def logout(self, *, access_token: str | None, refresh_token: str | None) -> None:
        """End the family that either cookie proves; works after the access token expired.
        A rotated refresh token here is still reuse and is handled as such."""
        principal = await self.authenticate(access_token)
        if principal is not None:
            async with user_session(self._db, principal.user_id) as s:
                await _revoke_family(s, principal.family_id, self._clock(), "logout")
            return
        digest = refresh_token_digest(refresh_token)
        if digest is None:
            return
        async with unscoped_session(self._db) as s:
            found = (await s.execute(_LOOKUP_REFRESH, {"digest": digest})).first()
        if found is None or found.revoked_at is not None:
            return
        if found.rotated_at is not None:
            await self._revoke_on_reuse(found.user_id, found.family_id, self._clock())
            return
        async with user_session(self._db, found.user_id) as s:
            await _revoke_family(s, found.family_id, self._clock(), "logout")

    async def revoke_all(self, principal: SessionPrincipal, *, keep_current: bool, reason: str = "logout_all") -> None:
        now = self._clock()
        conditions = [UserSession.user_id == principal.user_id, UserSession.revoked_at.is_(None)]
        if keep_current:
            conditions.append(UserSession.family_id != principal.family_id)
        async with user_session(self._db, principal.user_id) as s:
            await s.execute(update(UserSession).where(*conditions).values(revoked_at=now, revoked_reason=reason))


async def _user_active(s, user_id: uuid.UUID) -> bool:
    """Active and with a verified e-mail (SEC-041): either missing ends every session."""
    row = (await s.execute(select(User.status, User.email_verified_at).where(User.id == user_id))).first()
    return row is not None and row.status == "active" and row.email_verified_at is not None


async def _revoke_family(s, family_id: uuid.UUID, now: datetime, reason: str) -> None:
    await s.execute(
        update(UserSession)
        .where(UserSession.family_id == family_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now, revoked_reason=reason)
    )
