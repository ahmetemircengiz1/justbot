"""Mandatory TOTP: enrolment, sign-in verification, recovery codes, step-up (SEC-044, SEC-045).

Guessing: every code check first reserves an attempt on an escalating lock
(5 attempts, then 1/5/15/60 min), so a 6-digit code cannot be guessed in
bulk, also not with parallel requests. Two counters:
- sign-in (enrolment, verify, recovery) is counted per *user*, because a
  password holder can open any number of sessions;
- step-up is counted per *session family*: it needs a fully signed-in
  session, so someone who knows only the password cannot lock a signed-in
  user out of sensitive actions.
A success forgets the attempts but keeps the escalation level (it decays
after 24 h), so a guesser gains nothing from the real user's sign-ins.

Recovery codes complete a sign-in only; they never refresh a session that
already passed MFA, so they cannot stand in for the step-up TOTP check.

Races: enrolment locks the user row; the MFA stamp locks the session family
(see SessionService.mark_mfa_verified).

The secret leaves the server exactly once, in the enrolment response, and
the recovery codes exactly once, in the confirmation response. Nothing here
logs a secret, a code or an otpauth URI.
"""

from __future__ import annotations

import logging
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
from app.services.limits import AccountLockout, LimiterUnavailable
from app.services.limits.base import seconds_ceil

logger = logging.getLogger(__name__)

STEP_UP_WINDOW = timedelta(minutes=10)
LOCK_KEY_PREFIX = "mfa:"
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


def _signin_subject(principal: SessionPrincipal) -> str:
    return f"user:{principal.user_id.hex}"


def _step_up_subject(principal: SessionPrincipal) -> str:
    return f"stepup:{principal.family_id.hex}"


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

    async def _reserve_attempt(self, subject: str) -> None:
        reservation = await self._lockout.reserve(subject)
        if not reservation.allowed:
            raise ProblemError(429, "rate_limited", {"Retry-After": str(seconds_ceil(reservation.locked_ms))})

    async def _forget_attempts(self, subject: str) -> None:
        """After a committed success. A Redis failure here must not turn the success
        into an error: the stale attempts expire on their own."""
        try:
            await self._lockout.clear(subject, keep_level=True)
        except LimiterUnavailable:
            logger.warning("mfa_attempts_not_cleared")

    @staticmethod
    def _require_pending(principal: SessionPrincipal) -> None:
        """Sign-in steps are for sessions that have not passed MFA yet."""
        if principal.mfa_verified_at is not None:
            raise _conflict()

    async def _lock_user(self, s: AsyncSession, user_id: uuid.UUID):
        """The caller's row, locked for the rest of the transaction (serializes enrolment)."""
        return (
            await s.execute(
                select(User.email, User.totp_enabled_at).where(User.id == user_id).with_for_update()
            )
        ).one()

    async def _sealed_secret(self, s: AsyncSession) -> bytes | None:
        return (await s.execute(_SECRETS)).scalar_one_or_none()

    async def _check_totp(self, s: AsyncSession, user_id: uuid.UUID, code: str) -> bool:
        """Decrypt the stored secret, match the code, and consume its step (replay-safe)."""
        secret = self._box.open(user_id, await self._sealed_secret(s))
        if secret is None:
            return False
        step = totp.matching_step(secret, code, self._clock().timestamp())
        if step is None:
            return False
        return bool((await s.execute(_CONSUME_STEP, {"step": step})).scalar_one())

    async def _enrollment_state(self, principal: SessionPrincipal) -> tuple[bool, bool]:
        """(enrolled, has a pending secret), read before an attempt is spent."""
        async with user_session(self._db, principal.user_id) as s:
            enabled_at = (await s.execute(select(User.totp_enabled_at).where(User.id == principal.user_id))).scalar_one()
            return enabled_at is not None, await self._sealed_secret(s) is not None

    # --- enrolment -------------------------------------------------------------

    async def begin_enrollment(self, principal: SessionPrincipal) -> Enrollment:
        """A fresh secret for a user without TOTP; replaces an unconfirmed earlier one."""
        secret = totp.new_secret()
        async with user_session(self._db, principal.user_id) as s:
            row = await self._lock_user(s, principal.user_id)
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
        self._require_pending(principal)
        enrolled, pending_secret = await self._enrollment_state(principal)
        if enrolled or not pending_secret:
            raise _conflict()
        subject = _signin_subject(principal)
        await self._reserve_attempt(subject)
        now = self._clock()
        codes = totp.new_recovery_codes()
        async with user_session(self._db, principal.user_id) as s:
            row = await self._lock_user(s, principal.user_id)
            if row.totp_enabled_at is not None:
                raise _conflict()
            # Under the row lock: the secret checked is the one that gets enabled.
            if not await self._check_totp(s, principal.user_id, code):
                raise _invalid_code()
            await s.execute(
                update(User)
                .where(User.id == principal.user_id, User.totp_enabled_at.is_(None))
                .values(totp_enabled_at=now, updated_at=now)
            )
            await self._replace_recovery_codes(s, principal.user_id, codes, now)
            await self._sessions.mark_mfa_verified(s, principal, now)
        await self._forget_attempts(subject)
        return codes

    async def _replace_recovery_codes(self, s: AsyncSession, user_id: uuid.UUID, codes: list[str], now: datetime) -> None:
        await s.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
        for code in codes:
            digest = totp.recovery_code_hash(self._recovery_key, code)
            assert digest is not None  # generated codes always have the valid shape
            s.add(RecoveryCode(id=uuid7(), user_id=user_id, code_hash=digest, created_at=now))

    # --- sign-in and step-up ----------------------------------------------------

    async def _verify_totp(self, principal: SessionPrincipal, code: str, subject: str) -> None:
        await self._reserve_attempt(subject)
        now = self._clock()
        async with user_session(self._db, principal.user_id) as s:
            enabled_at = (await s.execute(select(User.totp_enabled_at).where(User.id == principal.user_id))).scalar_one()
            if enabled_at is None:
                raise _conflict()
            if not await self._check_totp(s, principal.user_id, code):
                raise _invalid_code()
            await self._sessions.mark_mfa_verified(s, principal, now)
        await self._forget_attempts(subject)

    async def verify(self, principal: SessionPrincipal, code: str) -> None:
        """Complete sign-in with a TOTP code."""
        self._require_pending(principal)
        enrolled, _ = await self._enrollment_state(principal)
        if not enrolled:
            raise _conflict()
        await self._verify_totp(principal, code, _signin_subject(principal))

    async def step_up(self, principal: SessionPrincipal, code: str) -> None:
        """Re-verify a signed-in session for a sensitive action (SEC-045)."""
        await self._verify_totp(principal, code, _step_up_subject(principal))

    async def use_recovery_code(self, principal: SessionPrincipal, code: str) -> int:
        """Complete sign-in with a single-use recovery code; returns how many remain."""
        self._require_pending(principal)
        subject = _signin_subject(principal)
        await self._reserve_attempt(subject)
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
        await self._forget_attempts(subject)
        return remaining


def mfa_is_recent(principal: SessionPrincipal, now: datetime) -> bool:
    verified = principal.mfa_verified_at
    return verified is not None and now - verified < STEP_UP_WINDOW
