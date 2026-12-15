"""Widget sessions: the short-lived credential of the hosted chat page (SEC-092, SEC-061, SEC-064).

Opening a session needs every proof the browser can give, in this order (cheapest first, so a
flood costs little): the request comes from the platform's chat origin; the address has not
opened too many sessions; the publishable key names an active widget of an active institution;
the page embedding the chat is one of the widget's origins (exact match), or the widget allows
direct access when there is none; and a Turnstile token solved on the chat page proves a human.
A widget a platform admin switched to "always ask" (SEC-064) takes only tokens of the
interactive Turnstile widget, verified with that widget's own secret: a token of the invisible
widget fails there, so the switch holds against a client that ignores the config. Renewals
are limited per address too.
Every failure is one generic problem; the reason is logged, never returned.

The token: `ws1.<b64url(payload)>.<b64url(tag)>`, a fixed payload (widget, institution, subject
hash, embedding origin hash, chain start, issue, expiry) under HMAC-SHA256 with a key derived
from WIDGET_TOKEN_SECRET. It is bound to the widget, the embedding origin and the subject; a
renewal keeps all three and the chain start, so a chain ends `MAX_CHAIN` after the human check
and the page must pass Turnstile again. Each use re-reads the widget: a disabled widget or a
suspended institution ends its sessions at once.

The subject (SEC-061) is the HMAC of a random id the hosted page keeps in its partitioned
storage; the raw id never leaves this module.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import math
import re
import struct
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text

from app.clock import Clock
from app.db import Database, tenant_session, unscoped_session
from app.errors import ProblemError
from app.models import Institution, Widget
from app.services.limits.human import HumanGate
from app.services.limits.sliding_window import SlidingWindowLimiter
from app.services.limits.tiers import AllowanceSettings, TieredLimiter, address_key, allowance_left, subject_key
from app.services.widgets.fields import canonical_origin, origin_of_page
from app.services.widgets.keys import PublishableKeys

logger = logging.getLogger(__name__)

SESSION_PURPOSE = "justbot/widget-session/v1"
SUBJECT_PURPOSE = "justbot/widget-subject/v1"
HUMAN_CHECK_ACTION = "widget_session"
TOKEN_VERSION = "ws1"
SESSION_TTL = timedelta(minutes=15)
MAX_CHAIN = timedelta(hours=12)
OPEN_WINDOW = timedelta(minutes=1)
_PAYLOAD = struct.Struct(">16s16s32s32sqqqB8s")
KEY_MARK_BYTES = 8  # the start of the key's HMAC digest: a rotated key ends the session
MODES = ("invisible", "always")  # the human check that opened the chain, by index
_TAG_BYTES = 32
_PAYLOAD_CHARS = math.ceil(_PAYLOAD.size * 4 / 3)
_SHAPE = re.compile(r"ws1\.([A-Za-z0-9_-]{%d})\.([A-Za-z0-9_-]{43})" % _PAYLOAD_CHARS)
TOKEN_LENGTH = len(TOKEN_VERSION) + 1 + _PAYLOAD_CHARS + 1 + 43
SUBJECT_ID = re.compile(r"[A-Za-z0-9_-]{22,64}")
_DIRECT = b"\x00" * 32
_LOOKUP_KEY = text("SELECT widget_id, institution_id, public_id FROM widget_lookup_key(:digest)")


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode_canonical(value: str) -> bytes | None:
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (binascii.Error, ValueError):
        return None
    return raw if _b64encode(raw) == value else None


def origin_digest(origin: str | None) -> bytes:
    """What the token binds: the embedding origin's SHA-256, or zeros for direct access."""
    return _DIRECT if origin is None else hashlib.sha256(origin.encode("ascii")).digest()


@dataclass(frozen=True)
class SessionClaims:
    widget_id: uuid.UUID
    institution_id: uuid.UUID
    subject: bytes  # the subject HMAC (32 bytes); its hex form keys the allowance
    origin: bytes  # origin_digest of the embedding page
    started_at: datetime
    issued_at: datetime
    expires_at: datetime
    mode: str = "invisible"  # the human check that opened the chain (SEC-064)
    key_mark: bytes = b"\x00" * KEY_MARK_BYTES  # which `pk_` key opened it

    @property
    def subject_hex(self) -> str:
        return self.subject.hex()


class SessionCodec:
    def __init__(self, key: bytes) -> None:
        if len(key) < 32:
            raise ValueError("session token key must be at least 32 bytes")
        self._key = key

    def _tag(self, signed_part: str) -> bytes:
        return hmac.new(self._key, signed_part.encode("ascii"), hashlib.sha256).digest()

    def encode(self, claims: SessionClaims) -> str:
        payload = _PAYLOAD.pack(
            claims.widget_id.bytes,
            claims.institution_id.bytes,
            claims.subject,
            claims.origin,
            math.floor(claims.started_at.timestamp()),
            math.floor(claims.issued_at.timestamp()),
            math.ceil(claims.expires_at.timestamp()),
            MODES.index(claims.mode),
            claims.key_mark,
        )
        signed_part = f"{TOKEN_VERSION}.{_b64encode(payload)}"
        return f"{signed_part}.{_b64encode(self._tag(signed_part))}"

    def decode(self, token: str | None, *, now: datetime) -> SessionClaims | None:
        """Claims of an authentic, unexpired token; None for anything else (never raises)."""
        if not isinstance(token, str) or len(token) != TOKEN_LENGTH:
            return None
        match = _SHAPE.fullmatch(token)
        if match is None:
            return None
        payload = _b64decode_canonical(match.group(1))
        tag = _b64decode_canonical(match.group(2))
        if payload is None or tag is None or len(payload) != _PAYLOAD.size or len(tag) != _TAG_BYTES:
            return None
        if not hmac.compare_digest(tag, self._tag(f"{TOKEN_VERSION}.{match.group(1)}")):
            return None
        widget, institution, subject, origin, started, issued, expires, mode, key_mark = _PAYLOAD.unpack(payload)
        if not started <= issued < expires or expires <= now.timestamp() or mode >= len(MODES):
            return None
        try:
            started_at, issued_at, expires_at = (datetime.fromtimestamp(t, UTC) for t in (started, issued, expires))
        except (OverflowError, OSError, ValueError):
            return None
        return SessionClaims(
            uuid.UUID(bytes=widget), uuid.UUID(bytes=institution), subject, origin, started_at, issued_at, expires_at,
            MODES[mode],
            key_mark,
        )


@dataclass(frozen=True)
class IssuedSession:
    token: str = field(repr=False)
    expires_at: datetime
    remaining: int
    resets_at: datetime | None
    # Seconds the token lives from issue: the page times its refresh with this, not by comparing
    # `expires_at` with its own clock, which may be off.
    expires_in: int = 0


@dataclass(frozen=True)
class WidgetSessionRules:
    chat_origin: str  # canonical
    open_ip_limit_per_minute: int
    allowance: AllowanceSettings


def _refused(code: str, status: int, reason: str) -> ProblemError:
    logger.info("widget_session_refused reason=%s", reason)
    return ProblemError(status, code)


class WidgetSessionService:
    def __init__(
        self,
        db: Database,
        codec: SessionCodec,
        keys: PublishableKeys,
        subject_secret: bytes,
        gates: dict[str, HumanGate | None],
        limiter: SlidingWindowLimiter,
        tiers: TieredLimiter,
        rules: WidgetSessionRules,
        clock: Clock,
    ) -> None:
        self._db = db
        self._codec = codec
        self._keys = keys
        self._subject_secret = subject_secret
        self._gates = gates
        self._limiter = limiter
        self._tiers = tiers
        self._rules = rules
        self._clock = clock

    async def open(
        self,
        *,
        key: str,
        embed_origin: str | None,
        subject_id: str,
        human_token: str,
        request_origin: str | None,
        ip: str | None,
    ) -> IssuedSession:
        self._require_chat_origin(request_origin)
        await self._throttle(ip, "widget_session")
        if not isinstance(subject_id, str) or SUBJECT_ID.fullmatch(subject_id) is None:
            raise ProblemError(400, "invalid_request")
        digest = self._keys.lookup_digest(key)
        if digest is None:
            raise _refused("unauthorized", 401, "key_malformed")
        async with unscoped_session(self._db) as s:
            found = (await s.execute(_LOOKUP_KEY, {"digest": digest})).first()
        if found is None:
            raise _refused("unauthorized", 401, "key_unknown")
        widget = await self._widget(found.widget_id, found.institution_id)
        if widget is None:
            raise _refused("unauthorized", 401, "widget_inactive")
        origin = self._embedding(embed_origin, widget)
        gate = self._gates.get(widget.human_check_mode)
        if gate is None:
            logger.error("widget_session_without_human_check mode=%s", widget.human_check_mode)
            raise ProblemError(503, "service_degraded")
        await gate.require(
            human_token, action=HUMAN_CHECK_ACTION, remote_ip=ip, chat_origins=[self._rules.chat_origin]
        )
        now = self._clock()
        subject = subject_key(self._subject_secret, found.public_id, subject_id)
        claims = SessionClaims(
            found.widget_id,
            found.institution_id,
            bytes.fromhex(subject),
            origin_digest(origin),
            now,
            now,
            now + SESSION_TTL,
            widget.human_check_mode,
            digest[:KEY_MARK_BYTES],
        )
        logger.info("widget_session_opened widget=%s direct=%s", found.public_id, origin is None)
        return await self._issued(claims, found.public_id, widget.usage_limit or {})

    async def refresh(self, token: str | None, *, request_origin: str | None, ip: str | None) -> IssuedSession:
        """A new token with the same bindings, without a new human check, while the chain is
        younger than MAX_CHAIN and the widget is still active."""
        self._require_chat_origin(request_origin)
        await self._throttle(ip, "widget_refresh")
        claims, widget = await self._authenticated(token)
        now = self._clock()
        if now - claims.started_at >= MAX_CHAIN:
            raise _refused("unauthorized", 401, "chain_expired")
        renewed = SessionClaims(
            claims.widget_id,
            claims.institution_id,
            claims.subject,
            claims.origin,
            claims.started_at,
            now,
            min(now + SESSION_TTL, claims.started_at + MAX_CHAIN),
            claims.mode,
            claims.key_mark,
        )
        return await self._issued(renewed, widget.public_id, widget.usage_limit or {})

    async def authenticate(self, token: str | None) -> SessionClaims:
        """The claims of a valid session of an active widget; 401 otherwise (for #95's routes)."""
        return (await self._authenticated(token))[0]

    async def _authenticated(self, token: str | None):
        """Every use re-checks what opening checked and may have changed since: the widget and
        its institution are active, its `pk_` key is the one that opened the chain, the embedding origin is still allowed (or direct access
        still on), and a widget switched to "always ask" ends chains opened without it."""
        claims = self._codec.decode(token, now=self._clock())
        if claims is None:
            raise _refused("unauthorized", 401, "token_invalid")
        widget = await self._widget(claims.widget_id, claims.institution_id)
        if widget is None:
            raise _refused("unauthorized", 401, "widget_inactive")
        if claims.origin == _DIRECT:
            if not widget.direct_access:
                raise _refused("unauthorized", 401, "direct_access_off")
        elif not any(hmac.compare_digest(claims.origin, origin_digest(o)) for o in widget.allowed_origins):
            raise _refused("unauthorized", 401, "embed_origin_removed")
        if not hmac.compare_digest(claims.key_mark, bytes(widget.key_hash)[:KEY_MARK_BYTES]):
            raise _refused("unauthorized", 401, "key_rotated")
        if widget.human_check_mode == "always" and claims.mode != "always":
            raise _refused("unauthorized", 401, "human_check_raised")
        return claims, widget

    # --- helpers ----------------------------------------------------------------------------

    def require_chat_origin(self, request_origin: str | None) -> None:
        """For the chat routes (#95): the same check as on the session routes."""
        self._require_chat_origin(request_origin)

    def _require_chat_origin(self, request_origin: str | None) -> None:
        """SEC-092: the chat UI only runs on the hosted page, so every session request carries
        the chat origin (browsers set `Origin` on a cross-origin POST; a script cannot)."""
        if request_origin != self._rules.chat_origin:
            raise _refused("origin_not_allowed", 403, "request_origin")

    async def _throttle(self, ip: str | None, kind: str) -> None:
        if not ip:
            logger.error("widget_session_without_client_ip")
            raise ProblemError(503, "service_degraded")
        # Keyed hash: a client address never stands in a Redis key name (an unkeyed hash of
        # an IPv4 address is reversed by trying all of them).
        hashed = hmac.new(self._subject_secret, f"ip:{address_key(ip)}".encode(), hashlib.sha256).hexdigest()[:32]
        decision = await self._limiter.hit(
            f"{kind}:ip:{hashed}", limit=self._rules.open_ip_limit_per_minute, window=OPEN_WINDOW
        )
        if not decision.allowed:
            raise ProblemError(429, "rate_limited", decision.headers())

    def _embedding(self, embed_origin: str | None, widget) -> str | None:
        """The embedding page's canonical origin, or None for direct access (SEC-092 layers 2, 3)."""
        if not embed_origin:  # absent, or an empty referrer: the page was opened directly
            if not widget.direct_access:
                raise _refused("origin_not_allowed", 403, "direct_access_off")
            return None
        try:
            origin = canonical_origin(origin_of_page(embed_origin), allow_local_http=True)
        except ProblemError:
            raise _refused("origin_not_allowed", 403, "embed_origin_malformed") from None
        if origin not in widget.allowed_origins:
            raise _refused("origin_not_allowed", 403, "embed_origin_not_allowed")
        return origin

    async def _widget(self, widget_id: uuid.UUID, institution_id: uuid.UUID):
        """The active widget of an active institution, read in that tenant; None otherwise."""
        async with tenant_session(self._db, institution_id) as s:
            return (
                await s.execute(
                    select(
                        Widget.public_id,
                        Widget.allowed_origins,
                        Widget.direct_access,
                        Widget.usage_limit,
                        Widget.human_check_mode,
                        Widget.key_hash,
                    )
                    .join(Institution, Institution.id == Widget.institution_id)
                    .where(
                        Widget.id == widget_id,
                        Widget.institution_id == institution_id,
                        Widget.status == "active",
                        Institution.status == "active",
                    )
                )
            ).first()

    async def _issued(self, claims: SessionClaims, widget_public_id: str, usage_limit: dict) -> IssuedSession:
        left = await allowance_left(
            self._tiers,
            self._clock,
            subject=claims.subject_hex,
            widget_id=widget_public_id,
            allowance=self._rules.allowance.for_bot(usage_limit),
        )
        lifetime = max(0, math.floor((claims.expires_at - claims.issued_at).total_seconds()))
        return IssuedSession(self._codec.encode(claims), claims.expires_at, left.remaining, left.resets_at, lifetime)
