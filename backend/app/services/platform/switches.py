"""Platform kill switches (OPS-073, Spec 07 section 9): the platform-wide search-only mode.

Bot pause, widget disable and institution suspend already have their own owners' and staff
routes; this is the one switch over every tenant. Read by each question (cached for a few
seconds per process, so a change reaches every worker within that time); changed only by
`admin` platform staff with a fresh TOTP check, recorded in the platform tenant's audit chain.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, update

from app.clock import Clock
from app.db import Database, scope_to_institution, unscoped_session, user_session
from app.errors import ProblemError
from app.ids import PLATFORM_INSTITUTION_ID
from app.models import PlatformSwitch
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.llm import LLMEvent, LLMProvider, LLMRequest
from app.services.audit.chain import record as audit_record
from app.services.identity.invites import Actor

logger = logging.getLogger(__name__)

SEARCH_ONLY = "search_only"
CACHE_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class SwitchView:
    name: str
    enabled: bool
    reason: str
    updated_at: datetime


class PlatformSwitches:
    def __init__(self, db: Database, clock: Clock, *, monotonic=time.monotonic) -> None:
        self._db = db
        self._clock = clock
        self._monotonic = monotonic
        self._cached: bool | None = None
        self._read_at = 0.0

    async def search_only(self) -> bool:
        """Whether no LLM may be called. A failed read keeps the last known state (the chat
        cannot run without the database anyway); never read before: off."""
        now = self._monotonic()
        if self._cached is not None and now - self._read_at < CACHE_SECONDS:
            return self._cached
        try:
            async with unscoped_session(self._db) as s:
                enabled = (
                    await s.execute(select(PlatformSwitch.enabled).where(PlatformSwitch.name == SEARCH_ONLY))
                ).scalar_one_or_none()
        except Exception:  # noqa: BLE001 - reported; the last known state stays
            logger.warning("platform_switch_read_failed name=%s", SEARCH_ONLY)
            return bool(self._cached)
        self._cached, self._read_at = bool(enabled), now
        return self._cached

    async def view(self, staff: Actor) -> SwitchView:
        async with user_session(self._db, staff.user_id) as s:
            row = (
                await s.execute(
                    select(PlatformSwitch.name, PlatformSwitch.enabled, PlatformSwitch.reason, PlatformSwitch.updated_at)
                    .where(PlatformSwitch.name == SEARCH_ONLY)
                )
            ).one_or_none()
        if row is None:
            raise ProblemError(404, "not_found")
        return SwitchView(row.name, row.enabled, row.reason, row.updated_at)

    async def set_search_only(self, staff: Actor, enabled: bool, reason: str, *, ip_hash: str | None) -> SwitchView:
        now = self._clock()
        async with user_session(self._db, staff.user_id) as s:
            before = (
                await s.execute(
                    select(PlatformSwitch.enabled, PlatformSwitch.reason)
                    .where(PlatformSwitch.name == SEARCH_ONLY)
                    .with_for_update()
                )
            ).one_or_none()
            if before is None:
                raise ProblemError(404, "not_found")
            row = (
                await s.execute(
                    update(PlatformSwitch)
                    .where(PlatformSwitch.name == SEARCH_ONLY)
                    .values(enabled=enabled, reason=reason, updated_at=now, updated_by=staff.user_id)
                    .returning(PlatformSwitch.name, PlatformSwitch.enabled, PlatformSwitch.reason, PlatformSwitch.updated_at)
                )
            ).one_or_none()
            if row is None:  # the staff policy refused (not admin)
                raise ProblemError(403, "forbidden")
            # Every change is recorded: a new reason too (who said why), by its own action.
            if before.enabled != enabled:
                action = "platform.search_only_on" if enabled else "platform.search_only_off"
            elif before.reason != reason:
                action = "platform.search_only_reason"
            else:
                action = None
            if action is not None:
                await scope_to_institution(s, PLATFORM_INSTITUTION_ID)
                await audit_record(
                    s,
                    institution_id=PLATFORM_INSTITUTION_ID,
                    actor_type="staff",
                    actor_id=staff.public_id,
                    action=action,
                    target=SEARCH_ONLY,
                    ip_hash=ip_hash,
                )
        # This process sees its own change at once; the others within CACHE_SECONDS.
        self._cached, self._read_at = enabled, self._monotonic()
        logger.warning("platform_search_only enabled=%s", enabled)
        return SwitchView(row.name, row.enabled, row.reason, row.updated_at)


class SwitchedLLM(LLMProvider):
    """An LLM that refuses every call while the platform is search-only, before any provider call
    or budget reservation: for the worker's own pipelines (the publish gate), which do not go
    through the chat's orchestrator check. The refusal is an outage to the caller."""

    def __init__(self, inner: LLMProvider, search_only: Callable[[], Awaitable[bool]]) -> None:
        self._inner = inner
        self._search_only = search_only
        self.name = inner.name
        self.model_id = inner.model_id

    async def stream(self, request: LLMRequest) -> AsyncIterator[LLMEvent]:  # type: ignore[override]
        if await self._search_only():
            raise ProviderError(ProviderErrorKind.UNAVAILABLE, self.name, "platform search-only")
        async for event in self._inner.stream(request):
            yield event
