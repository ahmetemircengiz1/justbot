"""Mandatory TOTP: enrolment, sign-in verification, recovery codes, step-up (SEC-044, SEC-045).

Every code check first reserves an attempt on a per-user escalating lock
(5 attempts, then 1/5/15/60 min), so a 6-digit code cannot be guessed in
bulk, also not with parallel requests. A success clears it.

The secret leaves the server exactly once, in the enrolment response, and
the recovery codes exactly once, in the confirmation response. Nothing here
logs a secret, a code or an otpauth URI.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, user_session
from app.errors import ProblemError
from app.ids import uuid7
from app.models import RecoveryCode, User
from app.services.auth import totp
from app.services.auth.sessions import SessionPrincipal, SessionService
from app.services.limits import AccountLockout
from app.services.limits.base import seconds_ceil

STEP_UP_WINDOW = timedelta(minutes=10)
LOCK_KEY_PREFIX = "mfa:user:"
LOCK_THRESHOLD = 5
LOCK_SCHEDULE = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=60))
ATTEMPT_WINDOW = timedelta(hours=24)
LOCK_LEVEL_TTL = timedelta(hours=24)

_SECRETS = text("SELECT totp_secret_enc FROM auth_user_secrets()")
_CONSUME_STEP = text("SELECT auth_consume_totp_step(:step)")


@dataclass(frozen=True)
class Enrollment:
    secret: str  # base32, for manual entry
    otpauth_uri: str


def _invalid_code() -> ProblemError:
    return ProblemError(400, "invalid_mfa_code")


def _conflict() -> ProblemError:
    return ProblemError(409, "conflict")


class MfaService:
    def __init__(
        self,
        db: Database,
        box: totp.SecretBox,
        recovery_key: bytes,
        sessions: SessionService,
        lockout: AccountLockout,
        clock: Clock,
    ) -> None:
        self._db = db
        self._box = box
        self._recovery_key = recovery_key
        self._sessions = sessions
        self._lockout = lockout
        self._clock = clock

    # --- guards -------------------------------------------------------------

    async def _reserve_attempt(self, user_id: uuid.UUID) -> None:
        reservation = await self._lockout.reserve(user_id.hex)
        if not reservation.allowed:
            raise ProblemError(429, "rate_limited", {"Retry-After": str(seconds_ceil(reservation.locked_ms))})

    async def _enrolled_at(self, s: AsyncSession, user_id: uuid.UUID) -> datetime | None:
        return (await s.execute(select(User.totp_enabled_at).where(User.id == user_id))).scalar_one()

    async def _check_totp(self, s: AsyncSession, user_id: uuid.UUID, code: str) -> bool:
        """Decrypt the stored secret, match the code, and consume its step (replay-safe)."""
        sealed = (await s.execute(_SECRETS)).scalar_one_or_none()
        secret = self._box.open(user_id, sealed)
        if secret is None:
            return False
        step = totp.matching_step(secret, code, self._clock().timestamp())
        if step is None:
            return False
        return bool((await s.execute(_CONSUME_STEP, {"step": step})).scalar_one())

    # --- enrolment -------------------------------------------------------------

    async def begin_enrollment(self, principal: SessionPrincipal) -> Enrollment:
        """A fresh secret for a user without TOTP; replaces an unconfirmed earlier one."""
        secret = totp.new_secret()
        async with user_session(self._db, principal.user_id) as s:
            row = (await s.execute(select(User.email, User.totp_enabled_at).where(User.id == principal.user_id))).one()
            if row.totp_enabled_at is not None:
                raise _conflict()
            await s.execute(
                update(User)
                .where(User.id == principal.user_id)
                .values(
                    totp_secret_enc=self._box.seal(principal.user_id, secret),
                    totp_last_step=None,
                    updated_at=self._clock(),
                )
            )
        return Enrollment(totp.secret_base32(secret), totp.provisioning_uri(secret, row.email))

    async def confirm_enrollment(self, principal: SessionPrincipal, code: str) -> list[str]:
        """Turn TOTP on with a first valid code; returns the recovery codes (shown once)."""
        await self._reserve_attempt(principal.user_id)
        now = self._clock()
        codes = totp.new_recovery_codes()
        async with user_session(self._db, principal.user_id) as s:
            if await self._enrolled_at(s, principal.user_id) is not None:
                raise _conflict()
            if not await self._check_totp(s, principal.user_id, code):
                raise _invalid_code()
            await s.execute(update(User).where(User.id == principal.user_id).values(totp_enabled_at=now, updated_at=now))
            await self._replace_recovery_codes(s, principal.user_id, codes, now)
            await self._sessions.mark_mfa_verified(s, principal, now)
        await self._lockout.clear(principal.user_id.hex)
        return codes

    async def _replace_recovery_codes(self, s: AsyncSession, user_id: uuid.UUID, codes: list[str], now: datetime) -> None:
        await s.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
        for code in codes:
            digest = totp.recovery_code_hash(self._recovery_key, code)
            assert digest is not None  # generated codes always have the valid shape
            s.add(RecoveryCode(id=uuid7(), user_id=user_id, code_hash=digest, created_at=now))

    # --- sign-in and step-up ----------------------------------------------------

    async def verify(self, principal: SessionPrincipal, code: str) -> None:
        """Complete sign-in, or re-verify for a sensitive action (step-up)."""
        await self._reserve_attempt(principal.user_id)
        now = self._clock()
        async with user_session(self._db, principal.user_id) as s:
            if await self._enrolled_at(s, principal.user_id) is None:
                raise _conflict()
            if not await self._check_totp(s, principal.user_id, code):
                raise _invalid_code()
            await self._sessions.mark_mfa_verified(s, principal, now)
        await self._lockout.clear(principal.user_id.hex)

    async def use_recovery_code(self, principal: SessionPrincipal, code: str) -> int:
        """Complete sign-in with a single-use recovery code; returns how many remain."""
        await self._reserve_attempt(principal.user_id)
        now = self._clock()
        digest = totp.recovery_code_hash(self._recovery_key, code)
        if digest is None:
            raise _invalid_code()
        async with user_session(self._db, principal.user_id) as s:
            used = (
                await s.execute(
                    update(RecoveryCode)
                    .where(
                        RecoveryCode.user_id == principal.user_id,
                        RecoveryCode.code_hash == digest,
                        RecoveryCode.used_at.is_(None),
                    )
                    .values(used_at=now)
                    .returning(RecoveryCode.id)
                )
            ).first()
            if used is None:
                raise _invalid_code()
            await self._sessions.mark_mfa_verified(s, principal, now)
            remaining = len(
                (
                    await s.execute(
                        select(RecoveryCode.id).where(
                            RecoveryCode.user_id == principal.user_id, RecoveryCode.used_at.is_(None)
                        )
                    )
                ).all()
            )
        await self._lockout.clear(principal.user_id.hex)
        return remaining


def mfa_is_recent(principal: SessionPrincipal, now: datetime) -> bool:
    verified = principal.mfa_verified_at
    return verified is not None and now - verified < STEP_UP_WINDOW
