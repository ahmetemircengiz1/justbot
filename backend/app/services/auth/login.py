"""Panel login: e-mail + password, throttled, then the MFA step (SEC-043, SEC-044).

Order matters:
1. IP limit (10/min, every attempt counts) -> 429.
2. Account lock (keyed by an HMAC of the e-mail, known or not) -> 429.
3. Password check; unknown e-mails run a dummy Argon2 verify, so timing and
   the response are the same whether or not the account exists.
4. Failure -> counted toward the lock, generic 401 `invalid_credentials`.
5. Success -> lock state cleared, hash upgraded if parameters changed, and a
   session opened *without* MFA; the panel then goes to TOTP (#16).

Redis being unavailable stops the login with 503 (fail closed, SEC-065).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import unicodedata
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import text, update

from app.clock import Clock
from app.db import Database, unscoped_session, user_session
from app.errors import ProblemError
from app.models import User
from app.services.auth.passwords import PasswordPolicyError, PasswordService
from app.services.auth.sessions import IssuedSession, SessionService
from app.services.limits import AccountLockout, SlidingWindowLimiter
from app.services.limits.base import seconds_ceil

logger = logging.getLogger(__name__)

LOGIN_WINDOW = timedelta(minutes=1)
LOCK_THRESHOLD = 5
LOCK_SCHEDULE = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=60))
FAILURE_WINDOW = timedelta(hours=24)
LOCK_LEVEL_TTL = timedelta(hours=24)

_LOOKUP_USER = text(
    "SELECT user_id, password_hash, status, email_verified, totp_enabled FROM auth_lookup_user(:email)"
)


@dataclass(frozen=True)
class LoginResult:
    session: IssuedSession
    mfa_enrolled: bool


def email_subject(email: str, key: bytes) -> str:
    """Lock subject: keyed HMAC of the normalized address; the address itself is never stored."""
    normalized = unicodedata.normalize("NFKC", email).strip().casefold()
    return hmac.new(key, normalized.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()


class LoginService:
    def __init__(
        self,
        db: Database,
        passwords: PasswordService,
        sessions: SessionService,
        limiter: SlidingWindowLimiter,
        lockout: AccountLockout,
        *,
        subject_key: bytes,
        ip_hash,
        ip_limit_per_minute: int,
        clock: Clock,
    ) -> None:
        self._db = db
        self._passwords = passwords
        self._sessions = sessions
        self._limiter = limiter
        self._lockout = lockout
        self._subject_key = subject_key
        self._ip_hash = ip_hash
        self._ip_limit = ip_limit_per_minute
        self._clock = clock

    async def login(
        self, email: str, password: str, *, ip: str | None, user_agent: str | None
    ) -> tuple[LoginResult, dict[str, str]]:
        """The session and the RateLimit headers for the response; raises ProblemError otherwise."""
        decision = await self._limiter.hit(
            f"login:ip:{self._ip_hash(ip) or 'unknown'}", limit=self._ip_limit, window=LOGIN_WINDOW
        )
        limit_headers = decision.headers()
        if not decision.allowed:
            raise ProblemError(429, "rate_limited", limit_headers)

        subject = email_subject(email, self._subject_key)
        locked_ms = await self._lockout.locked_for_ms(subject)
        if locked_ms:
            raise ProblemError(429, "rate_limited", {**limit_headers, "Retry-After": str(seconds_ceil(locked_ms))})

        async with unscoped_session(self._db) as s:
            row = (await s.execute(_LOOKUP_USER, {"email": email})).first()
        if row is None or not row.password_hash:
            await self._passwords.dummy_verify(password)
            verified = False
        else:
            verified = await self._passwords.verify(row.password_hash, password)

        if not verified:
            await self._lockout.record_failure(subject)
            raise ProblemError(401, "invalid_credentials", limit_headers)
        if row.status != "active" or not row.email_verified:
            # The password was right, so this reveals nothing to a guesser; still the generic answer.
            raise ProblemError(401, "invalid_credentials", limit_headers)

        await self._lockout.clear(subject)
        await self._upgrade_hash(row.user_id, row.password_hash, password)
        issued = await self._sessions.start(row.user_id, ip=ip, user_agent=user_agent, mfa_verified=False)
        return LoginResult(issued, bool(row.totp_enabled)), limit_headers

    async def _upgrade_hash(self, user_id, stored_hash: str, password: str) -> None:
        """Re-hash with current Argon2 parameters after a successful login (SEC-042)."""
        if not self._passwords.needs_rehash(stored_hash):
            return
        try:
            new_hash = await self._passwords.hash(password)
        except PasswordPolicyError:
            # An old password that no longer meets the policy keeps its hash; a change flow handles it.
            return
        async with user_session(self._db, user_id) as s:
            await s.execute(
                update(User).where(User.id == user_id).values(password_hash=new_hash, updated_at=self._clock())
            )
        logger.info("password_hash_upgraded")
