"""Bots of an institution: list, read, create, edit, delete (Spec 01 §5.2, SEC-002, SEC-045, API-061).

Role matrix (Spec 04 §7.4): every member reads bots; owners and editors create
and edit them; only an owner deletes one, after a recent TOTP check and with
the bot's name typed to confirm. The route dependency reads the role from the
database; every write re-reads it inside its own transaction, under a lock on
the institution row, so a role lowered a moment ago is already in force.

That lock also serializes slug checks and the per-institution bot cap. Text
fields are NFC-normalized and refuse control, invisible and bidirectional
characters (a name is shown in the panel and the widget). Bots start as
drafts; an owner publishes one through the publish gate (Spec 06 section 7,
decision record 2026-12-19) and pauses it with a reason; both are kept in
`bot_status_changes`.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import is_public_id, public_id, uuid7
from app.models import Bot, BotStatusChange, DocumentVersion, Institution, Membership
from app.models.content import MAX_STATUS_REASON, MIN_STATUS_REASON
from app.providers.object_store import ObjectStore
from app.security.cursor import CursorCodec, Position
from app.services.audit.chain import record as audit_record
from app.services.identity.invites import Actor
from app.services.content.storage import remove_objects
from app.services.content.vocabulary import content_changed
from app.services.rag.rerank import MAX_TOP_K, MIN_TOP_K
from app.services.identity.members import Page, TenantPrincipal, _paged

EDITOR_UP = frozenset({"owner", "editor"})
OWNER = frozenset({"owner"})
MAX_STATUS_CHANGES_SHOWN = 20
LANGUAGES = ("tr", "en")
MAX_BOTS_PER_INSTITUTION = 50  # decision record 2026-12-10-bot-yonetimi
MAX_SAMPLE_QUESTIONS = 8
DEFAULT_ANNOUNCEMENT_TTL_DAYS = 180  # ING-071
MAX_SLUG = 63
# Lower-case ASCII words joined by single dashes; length checked separately.
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_LINE_SEPARATORS = (chr(0x2028), chr(0x2029))
CR, LF, TAB = chr(13), chr(10), chr(9)
_FOLD = str.maketrans({"ç": "c", "ğ": "g", "ı": "i", "ö": "o", "ş": "s", "ü": "u", "â": "a", "î": "i", "û": "u"})
# Zero-width, bidirectional and byte-order marks (ING-024 list): never part of a name.
_INVISIBLE = frozenset(
    [chr(c) for c in range(0x200B, 0x2010)]
    + [chr(c) for c in range(0x202A, 0x202F)]
    + [chr(c) for c in range(0x2066, 0x206A)]
    + [chr(0xFEFF)]
)


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


def clean_text(value: str, *, max_length: int, min_length: int = 0, multiline: bool = False) -> str:
    """NFC, trimmed; refuses control, invisible and bidi characters.

    Multiline fields keep newlines (CRLF and CR become LF) and tabs. Zero-width
    joiners are refused too, emoji sequences included: they are on the ING-024 list.
    Unassigned code points are refused, so nothing renders unpredictably later."""
    text = unicodedata.normalize("NFC", value)
    if multiline:
        text = text.replace(CR + LF, LF).replace(CR, LF)
    text = text.strip()
    allowed = (LF, TAB) if multiline else ()
    for char in text:
        if char in _INVISIBLE or char in _LINE_SEPARATORS:
            raise _invalid()
        if unicodedata.category(char) in ("Cc", "Cf", "Cs", "Co", "Cn") and char not in allowed:
            raise _invalid()
    if not min_length <= len(text) <= max_length:
        raise _invalid()
    return text


def slug_from(name: str) -> str:
    """A URL slug from a bot name: Turkish-aware lower case, folded to ASCII, dashes between words."""
    lowered = name.replace("I", "ı").replace("İ", "i").lower().translate(_FOLD)
    ascii_only = unicodedata.normalize("NFKD", lowered).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_only).strip("-")[:MAX_SLUG].strip("-")


def check_slug(slug: str) -> str:
    if len(slug) > MAX_SLUG or SLUG.fullmatch(slug) is None:
        raise _invalid()
    return slug


class _Keep:
    """Marks a setting the caller leaves as it is (None there means "back to the default")."""


KEEP = _Keep()


@dataclass(frozen=True)
class BotSettings:
    announcement_ttl_days: int = DEFAULT_ANNOUNCEMENT_TTL_DAYS
    contact_info: str = ""
    top_k: int | None = None  # None: the platform default (ARC-042)

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> BotSettings:
        """Tolerant of rows this service did not write: anything unexpected reads as the default."""
        ttl = raw.get("announcement_ttl_days")
        contact = raw.get("contact_info")
        top_k = raw.get("top_k")
        valid_ttl = isinstance(ttl, int) and not isinstance(ttl, bool) and 1 <= ttl <= 3650
        valid_top_k = isinstance(top_k, int) and not isinstance(top_k, bool) and MIN_TOP_K <= top_k <= MAX_TOP_K
        return cls(
            announcement_ttl_days=ttl if valid_ttl else DEFAULT_ANNOUNCEMENT_TTL_DAYS,  # type: ignore[arg-type]
            contact_info=contact if isinstance(contact, str) else "",
            top_k=top_k if valid_top_k else None,  # type: ignore[arg-type]
        )

    def to_json(self) -> dict[str, Any]:
        """The keys this service owns; `top_k` only when set (absent = the platform default)."""
        out: dict[str, Any] = {"announcement_ttl_days": self.announcement_ttl_days, "contact_info": self.contact_info}
        if self.top_k is not None:
            out["top_k"] = self.top_k
        return out


@dataclass(frozen=True)
class BotView:
    public_id: str
    name: str
    slug: str
    description: str
    topic_profile: str
    sample_questions: list[str]
    languages: list[str]
    status: str
    content_version: int
    published_version: int | None
    settings: BotSettings
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class BotChanges:
    """Fields to change; None leaves a field as it is."""

    name: str | None = None
    slug: str | None = None
    description: str | None = None
    topic_profile: str | None = None
    sample_questions: list[str] | None = None
    languages: list[str] | None = None
    announcement_ttl_days: int | None = None
    contact_info: str | None = None
    top_k: int | None | _Keep = KEEP


@dataclass(frozen=True)
class StatusChangeView:
    status: str
    reason: str | None  # None: published through a passed gate
    content_version: int
    actor_id: str
    created_at: datetime
    gate: str | None = None  # passed | overridden for a publish through the gate; None otherwise


_COLUMNS = (
    Bot.id,
    Bot.created_at,
    Bot.public_id,
    Bot.name,
    Bot.slug,
    Bot.description,
    Bot.topic_profile,
    Bot.sample_questions,
    Bot.languages,
    Bot.status,
    Bot.content_version,
    Bot.published_version,
    Bot.settings,
    Bot.updated_at,
)


def _view(row) -> BotView:
    return BotView(
        row.public_id,
        row.name,
        row.slug,
        row.description,
        row.topic_profile,
        list(row.sample_questions),
        list(row.languages),
        row.status,
        row.content_version,
        row.published_version,
        BotSettings.from_json(row.settings or {}),
        row.created_at,
        row.updated_at,
    )


def _languages(values: list[str]) -> list[str]:
    if not values or len(set(values)) != len(values) or any(v not in LANGUAGES for v in values):
        raise _invalid()
    return list(values)


def _questions(values: list[str]) -> list[str]:
    if len(values) > MAX_SAMPLE_QUESTIONS:
        raise _invalid()
    return [clean_text(v, min_length=3, max_length=200) for v in values]


def _ttl(days: int) -> int:
    if not 1 <= days <= 3650:
        raise _invalid()
    return days


def _top_k(value: int | None) -> int | None:
    if value is not None and not MIN_TOP_K <= value <= MAX_TOP_K:
        raise _invalid()
    return value


class BotService:
    def __init__(self, db: Database, cursors: CursorCodec, clock: Clock, store: ObjectStore | None = None) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock
        self._store = store

    # --- reads ------------------------------------------------------------------------------

    async def list(self, ctx: TenantPrincipal, *, limit: int, cursor: str | None) -> Page[BotView]:
        name = f"bots/{ctx.institution_public_id}"
        after = decode_after(self._cursors, name, cursor)
        query = _paged(select(*_COLUMNS).where(Bot.institution_id == ctx.institution_id), Bot.created_at, Bot.id, after, limit)
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            rows = (await s.execute(query)).all()
        return page_of(self._cursors, name, rows, limit)

    async def get(self, ctx: TenantPrincipal, bot_public_id: str) -> BotView:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            return _view(await self._row(s, ctx.institution_id, bot_public_id))

    # --- writes -----------------------------------------------------------------------------

    async def create(
        self,
        ctx: TenantPrincipal,
        *,
        name: str,
        slug: str | None,
        description: str,
        topic_profile: str,
        sample_questions: list[str],
        languages: list[str],
        announcement_ttl_days: int,
        contact_info: str,
        ip_hash: str | None,
        top_k: int | None = None,
    ) -> BotView:
        clean_name = clean_text(name, min_length=1, max_length=120)
        chosen_slug = check_slug(slug) if slug is not None else None
        settings = BotSettings(
            _ttl(announcement_ttl_days), clean_text(contact_info, max_length=500, multiline=True), _top_k(top_k)
        )
        values = {
            "description": clean_text(description, max_length=2000, multiline=True),
            "topic_profile": clean_text(topic_profile, max_length=4000, multiline=True),
            "sample_questions": _questions(sample_questions),
            "languages": _languages(languages),
        }
        now = self._clock()
        bot_id, bot_public_id = uuid7(), public_id("bot")
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await self._lock(s, ctx, EDITOR_UP)
            count = (
                await s.execute(select(func.count()).select_from(Bot).where(Bot.institution_id == ctx.institution_id))
            ).scalar_one()
            if count >= MAX_BOTS_PER_INSTITUTION:
                raise ProblemError(409, "bot_limit_reached")
            if chosen_slug is not None:
                await self._slug_free(s, ctx.institution_id, chosen_slug, except_bot=None)
                clean_slug = chosen_slug
            else:
                clean_slug = await self._derived_slug(s, ctx.institution_id, clean_name)
            s.add(
                Bot(
                    id=bot_id,
                    public_id=bot_public_id,
                    institution_id=ctx.institution_id,
                    name=clean_name,
                    slug=clean_slug,
                    settings=settings.to_json(),
                    created_at=now,
                    updated_at=now,
                    **values,
                )
            )
            await s.flush()
            await self._audit(s, ctx, "bot.created", bot_public_id, {"slug": clean_slug}, ip_hash)
            return _view(await self._row(s, ctx.institution_id, bot_public_id))

    async def update(self, ctx: TenantPrincipal, bot_public_id: str, changes: BotChanges, *, ip_hash: str | None) -> BotView:
        values: dict[str, Any] = {}
        if changes.name is not None:
            values["name"] = clean_text(changes.name, min_length=1, max_length=120)
        if changes.slug is not None:
            values["slug"] = check_slug(changes.slug)
        if changes.description is not None:
            values["description"] = clean_text(changes.description, max_length=2000, multiline=True)
        if changes.topic_profile is not None:
            values["topic_profile"] = clean_text(changes.topic_profile, max_length=4000, multiline=True)
        if changes.sample_questions is not None:
            values["sample_questions"] = _questions(changes.sample_questions)
        if changes.languages is not None:
            values["languages"] = _languages(changes.languages)
        ttl = _ttl(changes.announcement_ttl_days) if changes.announcement_ttl_days is not None else None
        contact = (
            clean_text(changes.contact_info, max_length=500, multiline=True) if changes.contact_info is not None else None
        )
        top_k = changes.top_k if isinstance(changes.top_k, _Keep) else _top_k(changes.top_k)
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await self._lock(s, ctx, EDITOR_UP)
            row = await self._row(s, ctx.institution_id, bot_public_id, lock=True)
            ttl_changed = top_k_changed = False
            if ttl is not None or contact is not None or not isinstance(top_k, _Keep):
                current = BotSettings.from_json(row.settings or {})
                ttl_changed = ttl is not None and ttl != current.announcement_ttl_days
                updated = BotSettings(
                    ttl if ttl is not None else current.announcement_ttl_days,
                    contact if contact is not None else current.contact_info,
                    current.top_k if isinstance(top_k, _Keep) else top_k,
                )
                top_k_changed = updated.top_k != current.top_k
                if updated != current:
                    # Merge: keys other services own (collections, ...) stay; a top_k back to the
                    # default leaves the row without the key.
                    merged = {k: v for k, v in (row.settings or {}).items() if k != "top_k"}
                    values["settings"] = {**merged, **updated.to_json()}
            changed = sorted(k for k, v in values.items() if v != getattr(row, k))
            if "slug" in changed:
                await self._slug_free(s, ctx.institution_id, values["slug"], except_bot=row.id)
            if changed:
                # The profile a question is routed by is built from these two (RAG-110).
                stale = {"profile_version": None} if {"description", "sample_questions"} & set(changed) else {}
                await s.execute(
                    update(Bot)
                    .where(Bot.id == row.id)
                    .values(**{k: values[k] for k in changed}, **stale, updated_at=self._clock())
                )
                # What the answer prompt shows (the bot's name) or what decides whether and from
                # what the bot answers (the topic judge, its languages, which announcements are
                # searchable, how many passages the answer is written from) retires its cached
                # answers.
                if {"name", "topic_profile", "languages"} & set(changed) or ttl_changed or top_k_changed:
                    await content_changed(s, ctx.institution_id, row.id)
                await self._audit(s, ctx, "bot.updated", bot_public_id, dict.fromkeys(changed, True), ip_hash)
            return _view(await self._row(s, ctx.institution_id, bot_public_id))

    async def delete(self, ctx: TenantPrincipal, bot_public_id: str, confirm_name: str, *, ip_hash: str | None) -> None:
        """Owner only; the bot's sources, documents, versions, chunks and jobs go with it (FK
        cascade, one transaction), then its stored files (after the commit; a file whose delete
        fails is left to the orphan sweep). A job of the bot still running loses its row and
        stops at its next write."""
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await self._lock(s, ctx, frozenset({"owner"}))
            row = await self._row(s, ctx.institution_id, bot_public_id, lock=True)
            # API-061: the destructive action names its target; checked on the server too.
            if unicodedata.normalize("NFC", confirm_name).strip() != row.name:
                raise _invalid()
            keys = list(
                (
                    await s.execute(
                        select(DocumentVersion.storage_key).where(
                            DocumentVersion.institution_id == ctx.institution_id,
                            DocumentVersion.bot_id == row.id,
                            DocumentVersion.storage_key.is_not(None),
                        )
                    )
                ).scalars()
            )
            await s.execute(delete(Bot).where(Bot.id == row.id, Bot.institution_id == ctx.institution_id))
            await self._audit(
                s, ctx, "bot.deleted", bot_public_id, {"status": row.status, "files": len(keys)}, ip_hash
            )
        await remove_objects(self._store, ctx.institution_id, keys)

    async def set_status(
        self,
        ctx: TenantPrincipal,
        bot_public_id: str,
        status: str,
        reason: str | None,
        *,
        override_run: str | None = None,
        ip_hash: str | None,
    ) -> BotView:
        """An owner publishes (from draft or paused) or pauses (from published) a bot; anything
        else is a 409 `invalid_transition`. Roles re-read under the institution lock.

        Publishing goes through the publish gate (Spec 06 section 7, decision record
        2026-12-19-yayin-kapisi): it needs a run of the bot's current content version finished in
        the last 24 hours. Passed, the bot publishes (a reason is optional). Failed outside the
        attacks, the owner may override it with a reason, naming the run
        whose result was read (`override_run`; a newer one is a 409 `gate_changed`). Failed in the attacks,
        it never publishes. A pause still needs a reason. Publishing pins the content version the
        run measured."""
        from app.services.gate.service import bot_state, governing_run  # the gate builds on this module

        if status not in ("published", "paused"):
            raise _invalid()
        if status == "paused" and override_run is not None:
            raise _invalid()
        override = override_run is not None
        text = None
        if reason is not None or status == "paused" or override:
            text = clean_text(reason or "", min_length=MIN_STATUS_REASON, max_length=MAX_STATUS_REASON, multiline=True)
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await self._lock(s, ctx, OWNER)
            row = await self._row(s, ctx.institution_id, bot_public_id, lock=True)
            allowed_from = ("draft", "paused") if status == "published" else ("published",)
            if row.status not in allowed_from:
                raise ProblemError(409, "invalid_transition")
            now = self._clock()
            run_id, gate = None, None
            if status == "published":
                state = await bot_state(s, ctx.institution_id, bot_id=row.id)
                run = await governing_run(s, state, now)  # type: ignore[arg-type]
                if run is None:
                    raise ProblemError(409, "gate_required")
                if run.outcome == "failed":
                    raise ProblemError(409, "gate_security_failed")  # EVL-052: never overridden
                if run.outcome == "overridable" and not override:
                    raise ProblemError(409, "gate_failed")
                if override and run.public_id != override_run:
                    raise ProblemError(409, "gate_changed")  # not the result the owner read
                if run.outcome == "passed" and override:
                    raise _invalid()  # nothing to override
                run_id, gate = run.id, "overridden" if override else "passed"
            values: dict[str, Any] = {"status": status, "updated_at": now}
            if status == "published":
                values["published_version"] = row.content_version
            await s.execute(update(Bot).where(Bot.id == row.id).values(**values))
            s.add(
                BotStatusChange(
                    id=uuid7(),
                    institution_id=ctx.institution_id,
                    bot_id=row.id,
                    status=status,
                    reason=text,
                    content_version=row.content_version,
                    actor_id=ctx.user_public_id,
                    created_at=now,
                    gate_run_id=run_id,
                    override=override,
                )
            )
            action = "bot.published" if status == "published" else "bot.paused"
            metadata: dict[str, Any] = {"from": row.status}
            if gate is not None:
                metadata["gate"] = gate
            else:
                metadata["manual"] = True
            await self._audit(s, ctx, action, bot_public_id, metadata, ip_hash)
            return _view(await self._row(s, ctx.institution_id, bot_public_id))

    async def status_changes(self, ctx: TenantPrincipal, bot_public_id: str) -> list[StatusChangeView]:
        """The bot's latest status changes, newest first (at most MAX_STATUS_CHANGES_SHOWN)."""
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            row = await self._row(s, ctx.institution_id, bot_public_id)
            rows = (
                await s.execute(
                    select(
                        BotStatusChange.status,
                        BotStatusChange.reason,
                        BotStatusChange.content_version,
                        BotStatusChange.actor_id,
                        BotStatusChange.created_at,
                        BotStatusChange.gate_run_id,
                        BotStatusChange.override,
                    )
                    .where(BotStatusChange.institution_id == ctx.institution_id, BotStatusChange.bot_id == row.id)
                    .order_by(BotStatusChange.created_at.desc(), BotStatusChange.id.desc())
                    .limit(MAX_STATUS_CHANGES_SHOWN)
                )
            ).all()
        return [
            StatusChangeView(
                r.status,
                r.reason,
                r.content_version,
                r.actor_id,
                r.created_at,
                None if r.gate_run_id is None else "overridden" if r.override else "passed",
            )
            for r in rows
        ]

    # --- helpers ----------------------------------------------------------------------------

    @staticmethod
    async def _lock(s: AsyncSession, ctx: TenantPrincipal, allowed: frozenset[str]) -> None:
        """Serialize bot writes of the institution; re-check it is active and the caller's role.

        FOR NO KEY UPDATE: it excludes other writers and a status change (FOR UPDATE), but not the
        key-share locks that foreign key checks take, so an ingest inserting chunks of the same
        institution never waits on (or deadlocks with) an editor holding this lock."""
        status = (
            await s.execute(
                select(Institution.status).where(Institution.id == ctx.institution_id).with_for_update(key_share=True)
            )
        ).scalar_one_or_none()
        if status is None:
            raise _not_found()
        if status != "active":
            raise ProblemError(403, "forbidden")
        role = (
            await s.execute(
                select(Membership.role).where(
                    Membership.institution_id == ctx.institution_id, Membership.user_id == ctx.user_id
                )
            )
        ).scalar_one_or_none()
        if role is None:
            raise _not_found()
        if role not in allowed:
            raise ProblemError(403, "forbidden")

    @staticmethod
    async def _row(s: AsyncSession, institution_id: uuid.UUID, bot_public_id: str, *, lock: bool = False):
        if not is_public_id(bot_public_id, "bot"):
            raise _not_found()
        query = select(*_COLUMNS).where(Bot.institution_id == institution_id, Bot.public_id == bot_public_id)
        if lock:
            query = query.with_for_update()
        row = (await s.execute(query)).first()
        if row is None:
            raise _not_found()
        return row

    @staticmethod
    async def _derived_slug(s: AsyncSession, institution_id: uuid.UUID, name: str) -> str:
        """The slug from the name, made unique with a number (`-2`, `-3`, ...); `bot` for names
        without Latin letters or digits. The caller holds the institution lock."""
        base = slug_from(name) or "bot"
        taken = set((await s.execute(select(Bot.slug).where(Bot.institution_id == institution_id))).scalars())
        if base not in taken:
            return base
        for n in range(2, MAX_BOTS_PER_INSTITUTION + 2):
            suffix = f"-{n}"
            candidate = base[: MAX_SLUG - len(suffix)].rstrip("-") + suffix
            if candidate not in taken:
                return candidate
        raise ProblemError(409, "slug_taken")  # unreachable while the bot cap holds

    @staticmethod
    async def _slug_free(s: AsyncSession, institution_id: uuid.UUID, slug: str, *, except_bot: uuid.UUID | None) -> None:
        query = select(Bot.id).where(Bot.institution_id == institution_id, Bot.slug == slug)
        if except_bot is not None:
            query = query.where(Bot.id != except_bot)
        if (await s.execute(query)).first() is not None:
            raise ProblemError(409, "slug_taken")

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


def decode_after(cursors: CursorCodec, name: str, cursor: str | None) -> Position | None:
    if cursor is None:
        return None
    after = cursors.decode(name, cursor)
    if after is None:
        raise _invalid()
    return after


def page_of(cursors: CursorCodec, name: str, rows, limit: int) -> Page[BotView]:
    items = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        next_cursor = cursors.encode(name, Position(items[-1].created_at, items[-1].id))
    return Page([_view(r) for r in items], next_cursor)


async def support_bots(
    service, staff: Actor, institution_public_id: str, *, limit: int, cursor: str | None, ip_hash: str | None
) -> Page[BotView]:
    """An institution's bots for staff holding a metadata (or content) grant (SEC-050, SEC-051)."""
    name = f"support-bots/{institution_public_id}"
    after = decode_after(service._cursors, name, cursor)
    async with service.open_support_session(staff, institution_public_id, "metadata", "bots", ip_hash=ip_hash) as ctx:
        query = _paged(select(*_COLUMNS).where(Bot.institution_id == ctx.institution_id), Bot.created_at, Bot.id, after, limit)
        rows = (await ctx.session.execute(query)).all()
    return page_of(service._cursors, name, rows, limit)
