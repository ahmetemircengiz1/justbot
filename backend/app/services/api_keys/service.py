"""An institution's secret keys (SEC-090, SEC-091, API-021): made, rotated and revoked by an
owner in the panel, and looked up on every call of the institution API.

What a key may do (scopes, bots, networks, rate) is fixed when it is made; changing it means a
new key. The plain key leaves the service twice: in the answer to the create and to the rotation.
Everything that decides a call is read from the key's row on that call, so a revocation holds
from the next request on.
"""

from __future__ import annotations

import ipaddress
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, insert, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session, unscoped_session
from app.errors import ProblemError
from app.ids import is_public_id, public_id, uuid7
from app.models import ApiKey, Bot
from app.models.api_key import API_KEY_SCOPES, MAX_KEY_BOTS, MAX_KEY_NETWORKS
from app.security.cursor import CursorCodec, Position
from app.services.api_keys.keys import SecretKeys
from app.services.audit.chain import record as audit_record
from app.services.content.bots import BotService, clean_text
from app.services.identity.members import Page, TenantPrincipal, _paged
from app.services.limits.tiers import _parse_address

logger = logging.getLogger(__name__)

OWNER = ("owner",)
MAX_ACTIVE_KEYS = 20
DEFAULT_DAYS = 365
MAX_DAYS = 730
MAX_OVERLAP_HOURS = 24
LAST_USED_EVERY = timedelta(minutes=1)

_LOOKUP = text("SELECT key_id, institution_id FROM api_key_lookup(:key_hash)")

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


def networks(values: Sequence[str]) -> list[Network]:
    """CIDR networks, or single addresses; 400 for anything else. `10.0.0.5/24` is refused rather
    than widened to the whole /24, and so is a network that lets everyone in."""
    out: list[Network] = []
    for value in values:
        try:
            network = ipaddress.ip_network(value.strip(), strict=True)
        except ValueError:
            raise _invalid() from None
        if network.prefixlen == 0 or getattr(network.network_address, "scope_id", None):
            raise _invalid()
        if isinstance(network, ipaddress.IPv6Network) and network.network_address.ipv4_mapped is not None:
            raise _invalid()  # a caller's mapped address is compared as its IPv4
        if network not in out:
            out.append(network)
    if len(out) > MAX_KEY_NETWORKS:
        raise _invalid()
    return out


def address_allowed(ip: str | None, allowed: Sequence[Network]) -> bool:
    """Whether a caller's address is in the key's list; an empty list allows every address, and an
    unknown address is in no list."""
    if not allowed:
        return True
    address = _parse_address((ip or "").strip())
    if address is None:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address.version == network.version and address in network for network in allowed)


@dataclass(frozen=True)
class KeySpec:
    name: str
    scopes: list[str]
    bot_ids: list[str]  # public ids; empty: every bot
    ip_allowlist: list[str]
    expires_in_days: int = DEFAULT_DAYS
    rate_limit_per_min: int | None = None


@dataclass(frozen=True)
class KeyView:
    public_id: str
    name: str
    key_prefix: str
    scopes: list[str]
    all_bots: bool
    bot_ids: list[str]  # those that still exist
    ip_allowlist: list[str]
    rate_limit_per_min: int
    expires_at: datetime
    last_used_at: datetime | None
    previous_valid_until: datetime | None  # the replaced key still works until then
    revoked_at: datetime | None
    created_at: datetime


@dataclass(frozen=True)
class KeyCreated:
    key: KeyView
    secret: str


@dataclass(frozen=True)
class KeyPrincipal:
    """The caller of an institution API request, from the key's row."""

    key_id: uuid.UUID
    key_public_id: str
    institution_id: uuid.UUID
    scopes: frozenset[str]
    bot_ids: frozenset[uuid.UUID]  # empty: every bot
    rate_per_minute: int

    def allows_bot(self, bot_id: uuid.UUID) -> bool:
        return not self.bot_ids or bot_id in self.bot_ids


class ApiKeyService:
    def __init__(self, db: Database, cursors: CursorCodec, clock: Clock, keys: SecretKeys, *, max_rate: int) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock
        self._keys = keys
        self._max_rate = max_rate

    # --- the panel --------------------------------------------------------------------------

    async def list(self, ctx: TenantPrincipal, *, limit: int, cursor: str | None) -> Page[KeyView]:
        name = f"api_keys/{ctx.institution_public_id}"
        after = None
        if cursor is not None:
            after = self._cursors.decode(name, cursor)
            if after is None:
                raise _invalid()
        query = _paged(select(ApiKey).where(ApiKey.institution_id == ctx.institution_id), ApiKey.created_at, ApiKey.id, after, limit)
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            rows = list((await s.execute(query)).scalars())
            items = rows[:limit]
            views = await self._views(s, ctx.institution_id, items)
            next_cursor = None
            if len(rows) > limit:
                next_cursor = self._cursors.encode(name, Position(items[-1].created_at, items[-1].id))
        return Page(views, next_cursor)

    async def create(self, ctx: TenantPrincipal, spec: KeySpec, *, ip_hash: str | None) -> KeyCreated:
        name = clean_text(spec.name, min_length=1, max_length=120)
        scopes = sorted(set(spec.scopes))
        if not scopes or not set(scopes) <= set(API_KEY_SCOPES) or not 1 <= spec.expires_in_days <= MAX_DAYS:
            raise _invalid()
        if spec.rate_limit_per_min is not None and not 1 <= spec.rate_limit_per_min <= self._max_rate:
            raise _invalid()
        allowed = networks(spec.ip_allowlist)
        secret, prefix, digest = self._keys.new()
        now = self._clock()
        key_id, key_public_id = uuid7(), public_id("key")
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, OWNER)
            active = await s.scalar(
                select(func.count())
                .select_from(ApiKey)
                .where(ApiKey.institution_id == ctx.institution_id, ApiKey.revoked_at.is_(None), ApiKey.expires_at > now)
            )
            if (active or 0) >= MAX_ACTIVE_KEYS:
                raise ProblemError(409, "conflict")
            bots = await self._bots(s, ctx.institution_id, spec.bot_ids)
            await s.execute(
                insert(ApiKey).values(
                    id=key_id,
                    public_id=key_public_id,
                    institution_id=ctx.institution_id,
                    name=name,
                    key_prefix=prefix,
                    key_hash=digest,
                    scopes=scopes,
                    bot_ids=bots,
                    ip_allowlist=allowed,
                    rate_limit_per_min=spec.rate_limit_per_min,
                    expires_at=now + timedelta(days=spec.expires_in_days),
                    created_by=ctx.user_public_id,
                    created_at=now,
                )
            )
            metadata = {"chat": "chat" in scopes, "sources_write": "sources:write" in scopes, "bots": len(bots), "networks": len(allowed)}
            await self._audit(s, ctx, "api_key.created", key_public_id, metadata, ip_hash)
            view = await self._view(s, ctx.institution_id, key_public_id)
        return KeyCreated(view, secret)

    async def rotate(
        self, ctx: TenantPrincipal, key_public_id: str, *, overlap_hours: int, expires_in_days: int, ip_hash: str | None
    ) -> KeyCreated:
        """A new secret for the same key. The replaced one works for `overlap_hours` more (never
        past its own expiry), so the institution can change its servers over; one replaced
        earlier stops at once."""
        if not 0 <= overlap_hours <= MAX_OVERLAP_HOURS or not 1 <= expires_in_days <= MAX_DAYS:
            raise _invalid()
        secret, prefix, digest = self._keys.new()
        now = self._clock()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, OWNER)
            row = await self._row(s, ctx.institution_id, key_public_id, lock=True)
            if row.revoked_at is not None:
                raise ProblemError(409, "conflict")
            until = min(now + timedelta(hours=overlap_hours), row.expires_at)
            kept = until > now
            await s.execute(
                update(ApiKey)
                .where(ApiKey.id == row.id, ApiKey.institution_id == ctx.institution_id)
                .values(
                    key_prefix=prefix,
                    key_hash=digest,
                    previous_key_hash=row.key_hash if kept else None,
                    previous_valid_until=until if kept else None,
                    expires_at=now + timedelta(days=expires_in_days),
                    rotated_at=now,
                )
            )
            await self._audit(s, ctx, "api_key.rotated", key_public_id, {"overlap_hours": overlap_hours}, ip_hash)
            view = await self._view(s, ctx.institution_id, key_public_id)
        return KeyCreated(view, secret)

    async def revoke(self, ctx: TenantPrincipal, key_public_id: str, *, ip_hash: str | None) -> None:
        """Both the key and one it replaced stop from the next request on. Again: no change."""
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, OWNER)
            row = await self._row(s, ctx.institution_id, key_public_id, lock=True)
            if row.revoked_at is not None:
                return
            await s.execute(
                update(ApiKey)
                .where(ApiKey.id == row.id, ApiKey.institution_id == ctx.institution_id)
                .values(revoked_at=self._clock(), previous_key_hash=None, previous_valid_until=None)
            )
            await self._audit(s, ctx, "api_key.revoked", key_public_id, {}, ip_hash)

    # --- the institution API ----------------------------------------------------------------

    async def authenticate(self, secret: str, ip: str | None) -> KeyPrincipal | None:
        """The key's principal, or None: unknown, malformed, revoked, expired, replaced, an
        inactive institution or an address outside its list. The caller cannot tell which."""
        digest = self._keys.lookup_digest(secret)
        if digest is None:
            return None
        async with unscoped_session(self._db) as s:
            found = (await s.execute(_LOOKUP, {"key_hash": digest})).first()
        if found is None:
            return None
        now = self._clock()
        async with tenant_session(self._db, found.institution_id) as s:
            row = await s.scalar(
                select(ApiKey).where(ApiKey.id == found.key_id, ApiKey.institution_id == found.institution_id)
            )
            if row is None or row.revoked_at is not None:
                return None
            current = row.key_hash == digest
            if row.expires_at <= now if current else row.previous_key_hash != digest or row.previous_valid_until <= now:
                return None
            if not address_allowed(ip, row.ip_allowlist):
                logger.warning("api_key_address_refused key=%s", row.public_id)
                return None
            principal = KeyPrincipal(
                row.id,
                row.public_id,
                row.institution_id,
                frozenset(row.scopes),
                frozenset(row.bot_ids),
                min(row.rate_limit_per_min or self._max_rate, self._max_rate),
            )
            # At most one write a minute per key, however busy it is.
            await s.execute(
                update(ApiKey)
                .where(
                    ApiKey.id == row.id,
                    ApiKey.institution_id == row.institution_id,
                    or_(ApiKey.last_used_at.is_(None), ApiKey.last_used_at <= now - LAST_USED_EVERY),
                )
                .values(last_used_at=now)
            )
        return principal

    async def bot(self, principal: KeyPrincipal, bot_public_id: str) -> uuid.UUID:
        """The bot of a request path; 404 for one of another institution or outside the key's list."""
        if not is_public_id(bot_public_id, "bot"):
            raise _not_found()
        async with tenant_session(self._db, principal.institution_id) as s:
            found = await s.scalar(
                select(Bot.id).where(Bot.public_id == bot_public_id, Bot.institution_id == principal.institution_id)
            )
        if found is None or not principal.allows_bot(found):
            raise _not_found()
        return found

    # --- rows -------------------------------------------------------------------------------

    @staticmethod
    async def _row(s: AsyncSession, institution_id: uuid.UUID, key_public_id: str, *, lock: bool = False) -> ApiKey:
        if not is_public_id(key_public_id, "key"):
            raise _not_found()
        query = select(ApiKey).where(ApiKey.public_id == key_public_id, ApiKey.institution_id == institution_id)
        row = await s.scalar((query.with_for_update() if lock else query).execution_options(populate_existing=True))
        if row is None:
            raise _not_found()
        return row

    async def _view(self, s: AsyncSession, institution_id: uuid.UUID, key_public_id: str) -> KeyView:
        row = await self._row(s, institution_id, key_public_id)
        return (await self._views(s, institution_id, [row]))[0]

    async def _views(self, s: AsyncSession, institution_id: uuid.UUID, rows: Sequence[ApiKey]) -> list[KeyView]:
        wanted = {bot for row in rows for bot in row.bot_ids}
        names: dict[uuid.UUID, str] = {}
        if wanted:
            found = await s.execute(select(Bot.id, Bot.public_id).where(Bot.institution_id == institution_id, Bot.id.in_(wanted)))
            names = {r.id: r.public_id for r in found}
        now = self._clock()
        return [
            KeyView(
                row.public_id,
                row.name,
                row.key_prefix,
                list(row.scopes),
                not row.bot_ids,
                [names[b] for b in row.bot_ids if b in names],
                [str(n) for n in row.ip_allowlist],
                min(row.rate_limit_per_min or self._max_rate, self._max_rate),
                row.expires_at,
                row.last_used_at,
                row.previous_valid_until if row.previous_valid_until is not None and row.previous_valid_until > now else None,
                row.revoked_at,
                row.created_at,
            )
            for row in rows
        ]

    @staticmethod
    async def _bots(s: AsyncSession, institution_id: uuid.UUID, public_ids: Sequence[str]) -> list[uuid.UUID]:
        wanted = list(dict.fromkeys(public_ids))
        if len(wanted) > MAX_KEY_BOTS or not all(is_public_id(b, "bot") for b in wanted):
            raise _invalid()
        if not wanted:
            return []
        found = {
            r.public_id: r.id
            for r in await s.execute(
                select(Bot.public_id, Bot.id).where(Bot.institution_id == institution_id, Bot.public_id.in_(wanted))
            )
        }
        if len(found) != len(wanted):  # another institution's bot looks like one that does not exist
            raise _not_found()
        return [found[b] for b in wanted]

    @staticmethod
    async def _audit(
        s: AsyncSession, ctx: TenantPrincipal, action: str, target: str, metadata: dict[str, Any], ip_hash: str | None
    ) -> None:
        await audit_record(
            s,
            institution_id=ctx.institution_id,
            actor_type="user",
            actor_id=ctx.user_public_id,
            action=action,
            target=target,
            metadata=metadata,
            ip_hash=ip_hash,
        )
