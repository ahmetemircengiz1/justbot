"""Contract end (SEC-135, #174; decision record 2026-12-24-sozlesme-sonu).

A platform admin ends an institution (`InstitutionService.transition(..., "end")`): its keys are
revoked at once and every lookup that wants an active institution refuses it. Its owners may
export documents and conversations (`ContractExport`) for `EXPORT_WINDOW`; then the daily job
deletes everything of it here, well within the 30 days the spec allows:

- in its own tenant session, as the app role, in bounded batches (`BATCH` rows a transaction;
  a bot, whose cascade holds its traces and cache, one at a time); the four tables the app role
  could not delete from accept it only for an ended institution (migration 033);
- the files of its document versions after each batch commits (the orphan sweep retries one
  that fails);
- the owners are told, then their memberships go, and `data_deleted_at` is stamped with an
  audit entry. The institution row and its audit chain stay: the law asks for the audit
  records, and the chain is anchored on the row.

Reruns are safe: what is gone deletes nothing, and an institution already stamped is not due.
User accounts are global (one may belong to other institutions): only memberships go.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update

from app.db import Database, tenant_session, unscoped_session
from app.i18n.mail import contract_data_deleted_message
from app.models import Institution
from app.models.identity import Membership, User
from app.services.audit.chain import record as audit_record
from app.services.content.storage import remove_objects
from app.services.ops.schedule import Partial

logger = logging.getLogger(__name__)

EXPORT_WINDOW = timedelta(days=28)  # the job is daily: deleted by day 29, the spec allows 30
BATCH = 1_000
BUDGET = timedelta(minutes=25)  # within the daily job's 30-minute limit

# Deleted in this order, children first, so no cascade is larger than one parent's rows.
# A bot goes alone: its cascade holds its jobs, gate runs, traces, cache and gaps. Memberships
# go last, after the owners were told (`finish`). audit_log stays (append-only, by law).
_PLAIN = ("conversations", "chunks")
_AFTER_DOCUMENTS = (
    ("bots", 1),
    ("widgets", BATCH),
    ("domains", BATCH),
    ("crawl_targets", BATCH),
    ("knowledge_gaps", BATCH),
    ("api_keys", BATCH),
    ("usage_daily", BATCH),
    ("usage_reports", BATCH),
    ("support_access_grants", BATCH),
    ("invites", BATCH),
)
TABLES = (*_PLAIN, "documents", *(t for t, _ in _AFTER_DOCUMENTS), "memberships")


def _delete(table: str) -> str:
    # `table` is one of the constants above, never input; the values are bound.
    return (
        f"DELETE FROM {table} WHERE ctid IN "
        f"(SELECT ctid FROM {table} WHERE institution_id = :iid LIMIT :n)"
    )


_DOCUMENTS = text(
    "WITH doomed AS (SELECT id FROM documents WHERE institution_id = :iid LIMIT :n),"
    " keys AS (SELECT v.storage_key FROM document_versions v"
    "   WHERE v.institution_id = :iid AND v.document_id IN (SELECT id FROM doomed) AND v.storage_key IS NOT NULL),"
    " gone AS (DELETE FROM documents WHERE institution_id = :iid AND id IN (SELECT id FROM doomed) RETURNING id)"
    " SELECT (SELECT count(*) FROM gone) AS n, ARRAY(SELECT storage_key FROM keys) AS keys"
)


async def _ended(s, institution_id: uuid.UUID) -> bool:
    """Checked in every transaction that deletes: only an ended institution, never another."""
    status = await s.scalar(
        select(Institution.status).where(Institution.id == institution_id).with_for_update(read=True)
    )
    return status == "ended"


async def purge_institution(
    db: Database, institution_id: uuid.UUID, store=None, *, batch: int = BATCH, deadline: float | None = None
) -> int:
    """Delete every row of the ended institution but its memberships, institution row and audit
    log; returns how many rows (cascades not counted). Partial when the deadline came first."""
    total = 0

    def late() -> bool:
        return deadline is not None and time.monotonic() >= deadline

    steps = [(t, batch) for t in _PLAIN] + [("documents", batch)] + [(t, min(n, batch)) for t, n in _AFTER_DOCUMENTS]
    for table, size in steps:
        while True:
            if late():
                return Partial(total)
            keys: list[str] = []
            async with tenant_session(db, institution_id) as s:
                if not await _ended(s, institution_id):
                    raise RuntimeError("institution is not ended")
                if table == "documents":
                    row = (await s.execute(_DOCUMENTS, {"iid": institution_id, "n": size})).one()
                    gone, keys = int(row.n), list(row.keys)
                else:
                    gone = (await s.execute(text(_delete(table)), {"iid": institution_id, "n": size})).rowcount or 0
            if keys:
                await remove_objects(store, institution_id, keys)
            total += gone
            if gone < size:
                break
    return total


async def finish(db: Database, institution_id: uuid.UUID, mailer=None, *, clock=None) -> int:
    """Tell the owners, delete the memberships, stamp the row and audit it. Returns the owners
    told. Called once the rest is gone."""
    async with tenant_session(db, institution_id) as s:
        owners = list(
            (
                await s.execute(
                    select(User.email)
                    .join(Membership, Membership.user_id == User.id)
                    .where(Membership.institution_id == institution_id, Membership.role == "owner")
                )
            ).scalars()
        )
        name = await s.scalar(select(Institution.name).where(Institution.id == institution_id))
    told = 0
    if mailer is None:
        logger.warning("contract_end_notice_skipped reason=no_mailer")
    for owner in owners:
        if mailer is None:
            break
        try:
            await mailer.send(contract_data_deleted_message(to=owner, institution_name=name or "-"))
            told += 1
        except Exception as error:  # noqa: BLE001 - best effort per owner, logged without the address
            logger.error("contract_end_notice_failed error=%s", type(error).__name__)
    async with tenant_session(db, institution_id) as s:
        if not await _ended(s, institution_id):
            raise RuntimeError("institution is not ended")
        memberships = (await s.execute(text(_delete("memberships")), {"iid": institution_id, "n": 1_000_000})).rowcount
        public_id = (
            await s.execute(
                update(Institution)
                .where(Institution.id == institution_id, Institution.data_deleted_at.is_(None))
                .values(data_deleted_at=text("now()"))
                .returning(Institution.public_id)
            )
        ).scalar_one_or_none()
        if public_id is not None:
            await audit_record(
                s,
                institution_id=institution_id,
                actor_type="system",
                actor_id=None,
                action="institution.data_deleted",
                target=public_id,
                metadata={"memberships": int(memberships or 0), "owners_notified": told},
                ip_hash=None,
            )
    logger.info("contract_end_purged owners_notified=%d", told)
    return told


async def purge_ended(
    db: Database, store=None, mailer=None, *, window: timedelta = EXPORT_WINDOW, budget: timedelta = BUDGET
) -> int:
    """The daily job: every institution whose window is over is emptied and stamped. One that
    fails does not stop the others; the job fails after all were tried."""
    async with unscoped_session(db) as s:
        due = list(
            (await s.execute(text("SELECT ended_institutions_due(:days)"), {"days": max(1, window.days)})).scalars()
        )
    deadline = time.monotonic() + budget.total_seconds()
    total, failed = 0, 0
    for institution_id in due:
        try:
            gone = await purge_institution(db, institution_id, store, deadline=deadline)
            total += gone
            if isinstance(gone, Partial):
                return Partial(total)  # the rest next run
            await finish(db, institution_id, mailer)
        except Exception as error:  # noqa: BLE001 - the others still run; the job fails below
            failed += 1
            logger.error("contract_end_purge_failed error=%s", type(error).__name__)
    if failed:
        raise RuntimeError(f"{failed} institution(s) not purged")
    return total


# --- the owners' export (during the window, or any time while active) ---------------------------

EXPORT_BATCH = 500

_CONVERSATION_ROWS = text(
    "SELECT m.id, m.created_at, m.public_id AS message, m.role, m.text_masked, c.public_id AS conversation,"
    " c.channel, b.public_id AS bot"
    " FROM messages m JOIN conversations c ON c.id = m.conversation_id AND c.institution_id = m.institution_id"
    " JOIN bots b ON b.id = m.bot_id AND b.institution_id = m.institution_id"
    " WHERE m.institution_id = :iid AND (m.created_at, m.id) > (:at, :id)"
    " ORDER BY m.created_at, m.id LIMIT :n"
)
_DOCUMENT_ROWS = text(
    "SELECT d.id, d.created_at, d.public_id AS document, d.title, d.original_filename, d.content_type,"
    " d.external_url, b.public_id AS bot"
    " FROM documents d JOIN bots b ON b.id = d.bot_id AND b.institution_id = d.institution_id"
    " WHERE d.institution_id = :iid AND (d.created_at, d.id) > (:at, :id)"
    " ORDER BY d.created_at, d.id LIMIT :n"
)
_START = {"at": datetime(1970, 1, 1, tzinfo=UTC), "id": uuid.UUID(int=0)}


class ContractExport:
    """An owner's copy of the institution's conversations (masked, as stored: SEC-031) and its
    documents (a list; each original through its own download), in short transactions."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def record(self, ctx, part: str, *, ip_hash: str | None) -> None:
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await audit_record(
                s,
                institution_id=ctx.institution_id,
                actor_type="user",
                actor_id=ctx.user_public_id,
                action="institution.exported",
                metadata={"part": part},
                ip_hash=ip_hash,
            )

    async def rows(self, ctx, part: str, panel_prefix: str):
        query = _CONVERSATION_ROWS if part == "conversations" else _DOCUMENT_ROWS
        after = dict(_START)
        while True:
            async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
                batch = (await s.execute(query, {"iid": ctx.institution_id, "n": EXPORT_BATCH, **after})).all()
            for row in batch:
                if part == "conversations":
                    yield {
                        "conversation": row.conversation,
                        "bot": row.bot,
                        "channel": row.channel,
                        "message": row.message,
                        "role": row.role,
                        "created_at": row.created_at.isoformat(),
                        "text_masked": row.text_masked,
                    }
                else:
                    yield {
                        "document": row.document,
                        "bot": row.bot,
                        "title": row.title,
                        "original_filename": row.original_filename,
                        "content_type": row.content_type,
                        "external_url": row.external_url,
                        "created_at": row.created_at.isoformat(),
                        "original": f"{panel_prefix}/{ctx.institution_public_id}/export/bots/{row.bot}/documents/{row.document}/original",
                    }
            if len(batch) < EXPORT_BATCH:
                return
            after = {"at": batch[-1].created_at, "id": batch[-1].id}
