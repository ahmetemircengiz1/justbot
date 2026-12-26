"""Institution lifecycle for platform staff (SEC-040, ARC-030).

`pending` on creation, `active` after staff approval, `suspended` and back.
Writes run in a user-scoped transaction with no tenant set, so only the
staff policies of migration 005 can let them through (admin role, never the
platform tenant); the transaction is then narrowed to the institution to
append the audit entry to its chain. Staff never get a policy on tenant
content tables (SEC-050).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.clock import Clock
from app.db import Database, scope_to_institution, user_session
from app.errors import ProblemError
from app.ids import PLATFORM_INSTITUTION_ID, is_public_id, public_id, uuid7
from app.models import Institution
from app.models.api_key import ApiKey
from app.security.cursor import CursorCodec, Position
from app.services.audit.chain import record as audit_record
from app.services.identity.domains import normalize_domains
from app.services.identity.invites import Actor

LIST_NAME = "platform/institutions"
MAX_PAGE = 100


@dataclass(frozen=True)
class InstitutionView:
    id: uuid.UUID
    public_id: str
    name: str
    slug: str
    status: str
    allowed_email_domains: list[str]
    created_at: datetime


@dataclass(frozen=True)
class InstitutionPage:
    items: list[InstitutionView]
    next_cursor: str | None


_COLUMNS = (
    Institution.id,
    Institution.public_id,
    Institution.name,
    Institution.slug,
    Institution.status,
    Institution.allowed_email_domains,
    Institution.created_at,
)

# Which statuses each transition starts from.
_TRANSITIONS = {
    "activate": (("pending", "suspended"), "active", "institution.activated"),
    "suspend": (("active",), "suspended", "institution.suspended"),
    # SEC-135: final. Keys are revoked at once; the data goes after the export window
    # (services/privacy/contract_end.py).
    "end": (("active", "suspended"), "ended", "institution.ended"),
}


def _view(row) -> InstitutionView:
    return InstitutionView(
        row.id, row.public_id, row.name, row.slug, row.status, list(row.allowed_email_domains), row.created_at
    )


def _domains(raw: list[str]) -> list[str]:
    try:
        return normalize_domains(raw)
    except ValueError:
        raise ProblemError(400, "invalid_request") from None


class InstitutionService:
    def __init__(self, db: Database, cursors: CursorCodec, clock: Clock) -> None:
        self._db = db
        self._cursors = cursors
        self._clock = clock

    async def list(self, staff: Actor, *, limit: int, cursor: str | None) -> InstitutionPage:
        limit = max(1, min(limit, MAX_PAGE))
        after: Position | None = None
        if cursor is not None:
            after = self._cursors.decode(LIST_NAME, cursor)
            if after is None:
                raise ProblemError(400, "invalid_request")
        query = select(*_COLUMNS).where(Institution.id != PLATFORM_INSTITUTION_ID)
        if after is not None:
            query = query.where(
                or_(
                    Institution.created_at < after.at,
                    and_(Institution.created_at == after.at, Institution.id < after.id),
                )
            )
        query = query.order_by(Institution.created_at.desc(), Institution.id.desc()).limit(limit + 1)
        async with user_session(self._db, staff.user_id) as s:
            rows = (await s.execute(query)).all()
        items = [_view(r) for r in rows[:limit]]
        next_cursor = None
        if len(rows) > limit:
            last = items[-1]
            next_cursor = self._cursors.encode(LIST_NAME, Position(last.created_at, last.id))
        return InstitutionPage(items, next_cursor)

    async def resolve(self, staff: Actor, institution_public_id: str) -> uuid.UUID:
        """Internal id of a visible, non-platform institution; 404 otherwise."""
        if not is_public_id(institution_public_id, "inst"):
            raise ProblemError(404, "not_found")
        async with user_session(self._db, staff.user_id) as s:
            found = (
                await s.execute(select(Institution.id).where(Institution.public_id == institution_public_id))
            ).scalar_one_or_none()
        if found is None or found == PLATFORM_INSTITUTION_ID:
            raise ProblemError(404, "not_found")
        return found

    async def create(
        self, staff: Actor, *, name: str, slug: str, allowed_email_domains: list[str], ip_hash: str | None
    ) -> InstitutionView:
        domains = _domains(allowed_email_domains)
        now = self._clock()
        institution_id = uuid7()
        row = Institution(
            id=institution_id,
            public_id=public_id("inst"),
            name=name,
            slug=slug,
            status="pending",
            allowed_email_domains=domains,
            created_at=now,
            updated_at=now,
        )
        try:
            async with user_session(self._db, staff.user_id) as s:
                s.add(row)
                await s.flush()
                await scope_to_institution(s, institution_id)
                await audit_record(
                    s,
                    institution_id=institution_id,
                    actor_type="staff",
                    actor_id=staff.public_id,
                    action="institution.created",
                    target=row.public_id,
                    metadata={"slug": slug, "domains": len(domains)},
                    ip_hash=ip_hash,
                )
        except IntegrityError:
            raise ProblemError(409, "conflict") from None  # slug taken
        return InstitutionView(institution_id, row.public_id, name, slug, "pending", domains, now)

    async def transition(
        self, staff: Actor, institution_id: uuid.UUID, change: str, *, ip_hash: str | None
    ) -> InstitutionView:
        sources, target_status, action = _TRANSITIONS[change]
        now = self._clock()
        async with user_session(self._db, staff.user_id) as s:
            before = (
                await s.execute(select(Institution.status).where(Institution.id == institution_id).with_for_update())
            ).scalar_one_or_none()
            if before is None:
                raise ProblemError(404, "not_found")
            if before not in sources:
                raise ProblemError(409, "conflict")
            values: dict = {"status": target_status, "updated_at": now}
            if target_status == "ended":
                values["ended_at"] = now
            row = (
                await s.execute(
                    update(Institution).where(Institution.id == institution_id).values(**values).returning(*_COLUMNS)
                )
            ).one()
            await scope_to_institution(s, institution_id)
            revoked = 0
            if target_status == "ended":
                revoked = len(
                    (
                        await s.execute(
                            update(ApiKey)
                            .where(ApiKey.institution_id == institution_id, ApiKey.revoked_at.is_(None))
                            .values(revoked_at=now, previous_key_hash=None, previous_valid_until=None)
                            .returning(ApiKey.id)
                        )
                    ).all()
                )
            await audit_record(
                s,
                institution_id=institution_id,
                actor_type="staff",
                actor_id=staff.public_id,
                action=action,
                target=row.public_id,
                metadata={"from": before, "to": target_status, **({"keys_revoked": revoked} if target_status == "ended" else {})},
                ip_hash=ip_hash,
            )
        return _view(row)

    async def set_monthly_budget(
        self, staff: Actor, institution_id: uuid.UUID, tokens: int, *, ip_hash: str | None
    ) -> int:
        """The institution's monthly token budget (SEC-063; 0: the platform default). A cost
        incident's lever (runbook maliyet-patlamasi): audited with the old and new figure."""
        now = self._clock()
        async with user_session(self._db, staff.user_id) as s:
            before = (
                await s.execute(
                    select(Institution.monthly_token_budget, Institution.public_id)
                    .where(Institution.id == institution_id)
                    .with_for_update()
                )
            ).first()
            if before is None:
                raise ProblemError(404, "not_found")
            row = (
                await s.execute(
                    update(Institution)
                    .where(Institution.id == institution_id)
                    .values(monthly_token_budget=tokens, updated_at=now)
                    .returning(Institution.monthly_token_budget)
                )
            ).first()
            if row is None:
                raise ProblemError(404, "not_found")
            if before.monthly_token_budget != tokens:
                await scope_to_institution(s, institution_id)
                await audit_record(
                    s,
                    institution_id=institution_id,
                    actor_type="staff",
                    actor_id=staff.public_id,
                    action="institution.budget_changed",
                    target=before.public_id,
                    metadata={"before": int(before.monthly_token_budget), "after": tokens},
                    ip_hash=ip_hash,
                )
        return int(row.monthly_token_budget)

    async def set_domains(
        self, staff: Actor, institution_id: uuid.UUID, allowed_email_domains: list[str], *, ip_hash: str | None
    ) -> InstitutionView:
        domains = _domains(allowed_email_domains)
        now = self._clock()
        async with user_session(self._db, staff.user_id) as s:
            row = (
                await s.execute(
                    update(Institution)
                    .where(Institution.id == institution_id)
                    .values(allowed_email_domains=domains, updated_at=now)
                    .returning(*_COLUMNS)
                )
            ).first()
            if row is None:
                raise ProblemError(404, "not_found")
            await scope_to_institution(s, institution_id)
            await audit_record(
                s,
                institution_id=institution_id,
                actor_type="staff",
                actor_id=staff.public_id,
                action="institution.domains_changed",
                target=row.public_id,
                metadata={"domains": len(domains)},
                ip_hash=ip_hash,
            )
        return _view(row)
