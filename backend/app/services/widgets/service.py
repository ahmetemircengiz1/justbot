"""Widgets of an institution, and the public config a widget shows (Spec 05 §3, §5; SEC-092).

Role matrix (Spec 04 §7.4, the widget and pk_ management row): every member reads widgets; owners and
editors create, edit, rotate keys and delete them. Writes re-check the role under the
institution lock, as bot writes do. The plain publishable key leaves the service twice only:
in the answer to the create and to the rotation, never in a read, a log or the audit trail.

The public config answers a widget's public id with what the hosted page needs and nothing
more: no origins, keys, limits or ids other than public ones. It lists only published bots,
in the widget's order; an unknown, disabled or foreign widget is one 404.
"""

from __future__ import annotations

import logging
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import Clock
from app.db import Database, tenant_session, unscoped_session
from app.errors import ProblemError
from app.ids import is_public_id, public_id, uuid7
from app.models import Bot, Widget, WidgetBot
from app.models.widget import MAX_WIDGET_BOTS
from app.security.cursor import CursorCodec, Position
from app.services.audit.chain import record as audit_record
from app.services.content.bots import EDITOR_UP, BotService, clean_text
from app.services.identity.invites import Actor
from app.services.identity.members import Page, TenantPrincipal, _paged
from app.services.widgets.fields import ON_PRIMARY, Theme, UsageLimit, canonical_origins, privacy_url
from app.services.widgets.keys import PublishableKeys

logger = logging.getLogger(__name__)

MAX_WIDGETS_PER_INSTITUTION = 20
CONFIG_SAMPLE_QUESTIONS = 3
_LOOKUP_PUBLIC = text("SELECT widget_id, institution_id FROM widget_lookup_public(:public_id)")


def _clamped(value: int | None, top: int) -> int | None:
    return None if value is None else min(value, top)


def _invalid() -> ProblemError:
    return ProblemError(400, "invalid_request")


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


@dataclass(frozen=True)
class WidgetRules:
    """Environment-dependent limits on what an editor may set."""

    allow_local_http: bool
    max_allowance: int
    max_window_hours: int


@dataclass(frozen=True)
class WidgetView:
    public_id: str
    name: str
    allowed_origins: list[str]
    theme: Theme
    usage_limit: UsageLimit
    privacy_url: str
    auto_routing: bool
    direct_access: bool
    human_check_mode: str
    status: str
    key_prefix: str
    key_rotated_at: datetime
    bot_ids: list[str]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class WidgetCreated:
    widget: WidgetView
    key: str = field(repr=False)


@dataclass(frozen=True)
class WidgetSpec:
    """Fields of a new widget, or the fields to change (None leaves one as it is).

    `theme` and `usage_limit` carry only the keys the caller sent: they are merged over the
    stored values, so a change of one theme key keeps the others. In `usage_limit` a key sent
    as None returns that limit to the platform default."""

    name: str | None = None
    allowed_origins: list[str] | None = None
    theme: dict[str, str] | None = None
    usage_limit: dict[str, int | None] | None = None
    privacy_url: str | None = None
    auto_routing: bool | None = None
    direct_access: bool | None = None
    status: str | None = None
    bot_ids: list[str] | None = None


@dataclass(frozen=True)
class BotCard:
    public_id: str
    name: str
    description: str
    sample_questions: list[str]
    languages: list[str]


@dataclass(frozen=True)
class EmbedView:
    allowed_origins: list[str]
    theme: Theme


@dataclass(frozen=True)
class PublicConfig:
    public_id: str
    name: str
    theme: Theme
    on_primary: str
    privacy_url: str
    auto_routing: bool
    direct_access: bool
    human_check_mode: str
    languages: list[str]
    bots: list[BotCard]


_COLUMNS = (
    Widget.id,
    Widget.public_id,
    Widget.name,
    Widget.allowed_origins,
    Widget.theme,
    Widget.usage_limit,
    Widget.privacy_url,
    Widget.auto_routing,
    Widget.direct_access,
    Widget.human_check_mode,
    Widget.status,
    Widget.key_prefix,
    Widget.key_rotated_at,
    Widget.created_at,
    Widget.updated_at,
)


class WidgetService:
    def __init__(
        self, db: Database, cursors: CursorCodec, clock: Clock, keys: PublishableKeys, rules: WidgetRules
    ) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock
        self._keys = keys
        self._rules = rules

    @property
    def rules(self) -> WidgetRules:
        """What an editor may set here (the panel checks a value against it before sending)."""
        return self._rules

    # --- reads ------------------------------------------------------------------------------

    async def list(self, ctx: TenantPrincipal, *, limit: int, cursor: str | None) -> Page[WidgetView]:
        name = f"widgets/{ctx.institution_public_id}"
        after = None
        if cursor is not None:
            after = self._cursors.decode(name, cursor)
            if after is None:
                raise _invalid()
        query = _paged(
            select(*_COLUMNS).where(Widget.institution_id == ctx.institution_id), Widget.created_at, Widget.id, after, limit
        )
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            rows = (await s.execute(query)).all()
            items = rows[:limit]
            views = [await self._view(s, ctx.institution_id, r) for r in items]
        next_cursor = None
        if len(rows) > limit:
            next_cursor = self._cursors.encode(name, Position(items[-1].created_at, items[-1].id))
        return Page(views, next_cursor)

    async def get(self, ctx: TenantPrincipal, widget_public_id: str) -> WidgetView:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            row = await self._row(s, ctx.institution_id, widget_public_id)
            return await self._view(s, ctx.institution_id, row)

    # --- writes -----------------------------------------------------------------------------

    async def create(self, ctx: TenantPrincipal, spec: WidgetSpec, *, ip_hash: str | None) -> WidgetCreated:
        if spec.name is None:
            raise _invalid()
        values = self._checked(spec, Theme(), UsageLimit())
        values.setdefault("theme", Theme().to_json())
        key, prefix, digest = self._keys.new()
        now = self._clock()
        widget_id, widget_public_id = uuid7(), public_id("wdg")
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            count = (
                await s.execute(
                    select(func.count()).select_from(Widget).where(Widget.institution_id == ctx.institution_id)
                )
            ).scalar_one()
            if count >= MAX_WIDGETS_PER_INSTITUTION:
                raise ProblemError(409, "conflict")
            bots = await self._bot_ids(s, ctx.institution_id, spec.bot_ids or [])
            await s.execute(
                insert(Widget).values(
                    id=widget_id,
                    public_id=widget_public_id,
                    institution_id=ctx.institution_id,
                    key_prefix=prefix,
                    key_hash=digest,
                    key_rotated_at=now,
                    created_at=now,
                    updated_at=now,
                    **values,
                )
            )
            await self._set_bots(s, ctx.institution_id, widget_id, bots)
            await self._audit(s, ctx, "widget.created", widget_public_id, {"bots": len(bots)}, ip_hash)
            row = await self._row(s, ctx.institution_id, widget_public_id)
            view = await self._view(s, ctx.institution_id, row)
        logger.info("widget_created widget=%s", widget_public_id)
        return WidgetCreated(view, key)

    async def update(
        self, ctx: TenantPrincipal, widget_public_id: str, spec: WidgetSpec, *, ip_hash: str | None
    ) -> WidgetView:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            row = await self._row(s, ctx.institution_id, widget_public_id, lock=True)
            values = self._checked(spec, Theme.from_json(row.theme or {}), UsageLimit.from_json(row.usage_limit or {}))
            changed = sorted(k for k, v in values.items() if v != getattr(row, k))
            bots_changed = False
            if spec.bot_ids is not None:
                bots = await self._bot_ids(s, ctx.institution_id, spec.bot_ids)
                current = await self._bot_public_ids(s, ctx.institution_id, row.id)
                if [public for _, public in bots] != current:
                    await s.execute(delete(WidgetBot).where(WidgetBot.widget_id == row.id))
                    await self._set_bots(s, ctx.institution_id, row.id, bots)
                    bots_changed = True
            if changed:
                await s.execute(
                    update(Widget)
                    .where(Widget.id == row.id)
                    .values(**{k: values[k] for k in changed}, updated_at=self._clock())
                )
            if changed or bots_changed:
                metadata: dict[str, Any] = dict.fromkeys(changed, True)
                if bots_changed:
                    metadata["bots"] = True
                await self._audit(s, ctx, "widget.updated", widget_public_id, metadata, ip_hash)
            row = await self._row(s, ctx.institution_id, widget_public_id)
            return await self._view(s, ctx.institution_id, row)

    async def rotate_key(self, ctx: TenantPrincipal, widget_public_id: str, *, ip_hash: str | None) -> WidgetCreated:
        """A new key; the old one stops working at once (a publishable key is embedded in pages,
        so a rotation is a replacement after a misuse, not a scheduled change)."""
        key, prefix, digest = self._keys.new()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            row = await self._row(s, ctx.institution_id, widget_public_id, lock=True)
            now = self._clock()
            await s.execute(
                update(Widget)
                .where(Widget.id == row.id)
                .values(key_prefix=prefix, key_hash=digest, key_rotated_at=now, updated_at=now)
            )
            await self._audit(s, ctx, "widget.key_rotated", widget_public_id, {}, ip_hash)
            row = await self._row(s, ctx.institution_id, widget_public_id)
            view = await self._view(s, ctx.institution_id, row)
        return WidgetCreated(view, key)

    async def delete(self, ctx: TenantPrincipal, widget_public_id: str, confirm_name: str, *, ip_hash: str | None) -> None:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            row = await self._row(s, ctx.institution_id, widget_public_id, lock=True)
            if unicodedata.normalize("NFC", confirm_name).strip() != row.name:  # API-061
                raise _invalid()
            await s.execute(delete(Widget).where(Widget.id == row.id, Widget.institution_id == ctx.institution_id))
            await self._audit(s, ctx, "widget.deleted", widget_public_id, {}, ip_hash)

    async def set_human_check_mode(
        self, staff: Actor, institution_id: uuid.UUID, widget_public_id: str, mode: str, *, ip_hash: str | None
    ) -> str:
        """Platform staff switch a widget to "always ask" under suspicious traffic, and back
        (SEC-064). Not a panel action: the institution cannot turn it off. Returns the mode."""
        if mode not in ("invisible", "always"):
            raise _invalid()
        async with tenant_session(self._db, institution_id) as s:
            row = await self._row(s, institution_id, widget_public_id, lock=True)
            if row.human_check_mode != mode:
                await s.execute(
                    update(Widget).where(Widget.id == row.id).values(human_check_mode=mode, updated_at=self._clock())
                )
                await audit_record(
                    s,
                    institution_id=institution_id,
                    actor_type="staff",
                    actor_id=staff.public_id,
                    action="widget.human_check_mode",
                    target=widget_public_id,
                    metadata={"mode": mode},
                    ip_hash=ip_hash,
                )
        return mode

    # --- public -----------------------------------------------------------------------------

    async def frame_origins(self, widget_public_id: str) -> list[str]:
        """The sites an active widget may be embedded in (its `frame-ancestors`, SEC-100);
        404 for an unknown or inactive one."""
        return (await self.embed_view(widget_public_id)).allowed_origins

    async def embed_view(self, widget_public_id: str) -> EmbedView:
        """What the embedding side needs of an active widget: its allowed sites and its theme
        (the hosted page's `frame-ancestors`, widget.js's button); 404 for an unknown or
        inactive one."""
        if not is_public_id(widget_public_id, "wdg"):
            raise _not_found()
        async with unscoped_session(self._db) as s:
            found = (await s.execute(_LOOKUP_PUBLIC, {"public_id": widget_public_id})).first()
        if found is None:
            raise _not_found()
        async with tenant_session(self._db, found.institution_id) as s:
            row = (
                await s.execute(
                    select(Widget.allowed_origins, Widget.theme).where(
                        Widget.id == found.widget_id,
                        Widget.institution_id == found.institution_id,
                        Widget.status == "active",
                    )
                )
            ).first()
        if row is None:
            raise _not_found()
        return EmbedView(list(row.allowed_origins), Theme.from_json(row.theme or {}))

    async def public_config(self, widget_public_id: str) -> PublicConfig:
        if not is_public_id(widget_public_id, "wdg"):
            raise _not_found()
        async with unscoped_session(self._db) as s:
            found = (await s.execute(_LOOKUP_PUBLIC, {"public_id": widget_public_id})).first()
        if found is None:
            raise _not_found()
        async with tenant_session(self._db, found.institution_id) as s:
            row = (
                await s.execute(
                    select(*_COLUMNS).where(
                        Widget.id == found.widget_id,
                        Widget.institution_id == found.institution_id,
                        Widget.status == "active",
                    )
                )
            ).first()
            if row is None:
                raise _not_found()
            bots = (
                await s.execute(
                    select(Bot.public_id, Bot.name, Bot.description, Bot.sample_questions, Bot.languages)
                    .join(WidgetBot, (WidgetBot.bot_id == Bot.id) & (WidgetBot.institution_id == Bot.institution_id))
                    .where(
                        WidgetBot.widget_id == row.id,
                        WidgetBot.institution_id == found.institution_id,
                        Bot.status == "published",
                    )
                    .order_by(WidgetBot.position)
                )
            ).all()
        theme = Theme.from_json(row.theme or {})
        cards = [
            BotCard(b.public_id, b.name, b.description, list(b.sample_questions)[:CONFIG_SAMPLE_QUESTIONS], list(b.languages))
            for b in bots
        ]
        languages = [lang for lang in ("tr", "en") if any(lang in card.languages for card in cards)]
        return PublicConfig(
            row.public_id,
            row.name,
            theme,
            ON_PRIMARY,
            row.privacy_url,
            row.auto_routing,
            row.direct_access,
            row.human_check_mode,
            languages,
            cards,
        )

    # --- helpers ----------------------------------------------------------------------------

    def _checked(self, spec: WidgetSpec, current_theme: Theme, current_limit: UsageLimit) -> dict[str, Any]:
        values: dict[str, Any] = {}
        if spec.name is not None:
            values["name"] = clean_text(spec.name, min_length=1, max_length=120)
        if spec.allowed_origins is not None:
            values["allowed_origins"] = canonical_origins(
                spec.allowed_origins, allow_local_http=self._rules.allow_local_http
            )
        if spec.theme is not None:
            theme = {**current_theme.to_json(), **spec.theme}
            values["theme"] = Theme.checked(
                theme["primary_color"], theme["position"], theme["default_language"]
            ).to_json()
        if spec.usage_limit is not None:
            # A stored value above a cap lowered since is clamped to it (the allowance applies the
            # cap anyway), so a change of the other field is not refused for a value not sent.
            limit = {
                "question_allowance": _clamped(current_limit.question_allowance, self._rules.max_allowance),
                "question_window_hours": _clamped(current_limit.question_window_hours, self._rules.max_window_hours),
                **spec.usage_limit,
            }
            values["usage_limit"] = UsageLimit.checked(
                limit["question_allowance"],
                limit["question_window_hours"],
                max_allowance=self._rules.max_allowance,
                max_hours=self._rules.max_window_hours,
            ).to_json()
        if spec.privacy_url is not None:
            values["privacy_url"] = privacy_url(spec.privacy_url)
        if spec.auto_routing is not None:
            values["auto_routing"] = spec.auto_routing
        if spec.direct_access is not None:
            values["direct_access"] = spec.direct_access
        if spec.status is not None:
            if spec.status not in ("active", "disabled"):
                raise _invalid()
            values["status"] = spec.status
        if spec.bot_ids is not None and (
            len(spec.bot_ids) > MAX_WIDGET_BOTS or len(set(spec.bot_ids)) != len(spec.bot_ids)
        ):
            raise _invalid()
        return values

    @staticmethod
    async def _bot_ids(s: AsyncSession, institution_id: uuid.UUID, public_ids: list[str]) -> list[tuple[uuid.UUID, str]]:
        """The institution's bots named, in the given order; 404 if any is not one of them."""
        if not public_ids:
            return []
        if not all(is_public_id(p, "bot") for p in public_ids):
            raise _not_found()
        rows = (
            await s.execute(
                select(Bot.id, Bot.public_id).where(Bot.institution_id == institution_id, Bot.public_id.in_(public_ids))
            )
        ).all()
        by_public = {r.public_id: r.id for r in rows}
        if len(by_public) != len(public_ids):
            raise _not_found()
        return [(by_public[p], p) for p in public_ids]

    @staticmethod
    async def _set_bots(
        s: AsyncSession, institution_id: uuid.UUID, widget_id: uuid.UUID, bots: list[tuple[uuid.UUID, str]]
    ) -> None:
        if bots:
            await s.execute(
                insert(WidgetBot),
                [
                    {"widget_id": widget_id, "institution_id": institution_id, "bot_id": bot_id, "position": i}
                    for i, (bot_id, _) in enumerate(bots)
                ],
            )

    @staticmethod
    async def _bot_public_ids(s: AsyncSession, institution_id: uuid.UUID, widget_id: uuid.UUID) -> list[str]:
        return list(
            (
                await s.execute(
                    select(Bot.public_id)
                    .join(WidgetBot, (WidgetBot.bot_id == Bot.id) & (WidgetBot.institution_id == Bot.institution_id))
                    .where(WidgetBot.widget_id == widget_id, WidgetBot.institution_id == institution_id)
                    .order_by(WidgetBot.position)
                )
            ).scalars()
        )

    @staticmethod
    async def _row(s: AsyncSession, institution_id: uuid.UUID, widget_public_id: str, *, lock: bool = False):
        if not is_public_id(widget_public_id, "wdg"):
            raise _not_found()
        query = select(*_COLUMNS).where(Widget.institution_id == institution_id, Widget.public_id == widget_public_id)
        if lock:
            query = query.with_for_update()
        row = (await s.execute(query)).first()
        if row is None:
            raise _not_found()
        return row

    async def _view(self, s: AsyncSession, institution_id: uuid.UUID, row) -> WidgetView:
        return WidgetView(
            row.public_id,
            row.name,
            list(row.allowed_origins),
            Theme.from_json(row.theme or {}),
            UsageLimit.from_json(row.usage_limit or {}),
            row.privacy_url,
            row.auto_routing,
            row.direct_access,
            row.human_check_mode,
            row.status,
            row.key_prefix,
            row.key_rotated_at,
            await self._bot_public_ids(s, institution_id, row.id),
            row.created_at,
            row.updated_at,
        )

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
