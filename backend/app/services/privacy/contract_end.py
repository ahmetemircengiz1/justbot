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

from sqlalchemy import func, select, text, update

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
# go last, after the owners were told (`notify`). audit_log stays (append-only, by law).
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
# Every tenant table but the kept ones (`institutions`, `audit_log`) and `memberships` (gone once
# the owners were told): all must be empty before the institution is stamped as deleted. A test
# holds this list to the database catalogue.
CHECKED_EMPTY = (
    "answer_cache", "api_keys", "bot_collections", "bot_status_changes", "bot_vocabulary", "bots", "chunks",
    "conflicts", "conversations", "crawl_pages", "crawl_targets", "document_versions", "documents", "domains",
    "feedback", "gate_runs", "invites", "jobs", "knowledge_gap_members", "knowledge_gaps", "messages",
    "query_traces", "sources", "support_access_grants", "usage_daily", "usage_reports", "widget_bots", "widgets",
)
NOTICE_GIVE_UP = timedelta(days=7)  # memberships go then even if no owner could be mailed


def _delete(table: str) -> str:
    # `table` is one of the constants above, never input; the values are bound.
    return (
        f"DELETE FROM {table} WHERE ctid IN "
        f"(SELECT ctid FROM {table} WHERE institution_id = :iid LIMIT :n)"
    )


def _exists(table: str) -> str:
    # `table` is one of CHECKED_EMPTY, never input; the value is bound.
    return f"SELECT EXISTS (SELECT 1 FROM {table} WHERE institution_id = :iid)"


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
    log; returns how many rows (cascades not counted). Partial when the deadline came first.

    A table is done only when a batch deletes nothing: a row another transaction changed while
    the batch ran is skipped by it (its version moved) and taken by the next."""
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
            if gone == 0:
                break
    return total


async def _left(s, institution_id: uuid.UUID) -> list[str]:
    """The tables that still hold a row of the institution."""
    left = []
    for table in CHECKED_EMPTY:
        found = await s.scalar(text(_exists(table)), {"iid": institution_id})
        if found:
            left.append(table)
    return left


async def stamp(db: Database, institution_id: uuid.UUID) -> bool:
    """Stamp `data_deleted_at` and audit it, only when no row of the institution is left; raises
    otherwise (the next run deletes the rest). True when this call stamped."""
    async with tenant_session(db, institution_id) as s:
        if not await _ended(s, institution_id):
            raise RuntimeError("institution is not ended")
        left = await _left(s, institution_id)
        if left:
            logger.error("contract_end_rows_left tables=%d", len(left))
            raise RuntimeError("rows of the ended institution remain")
        public_id = (
            await s.execute(
                update(Institution)
                .where(Institution.id == institution_id, Institution.data_deleted_at.is_(None))
                .values(data_deleted_at=text("now()"))
                .returning(Institution.public_id)
            )
        ).scalar_one_or_none()
        if public_id is None:
            return False
        await audit_record(
            s,
            institution_id=institution_id,
            actor_type="system",
            actor_id=None,
            action="institution.data_deleted",
            target=public_id,
            metadata={"tables_checked": len(CHECKED_EMPTY)},
            ip_hash=None,
        )
    return True


async def notify(db: Database, institution_id: uuid.UUID, mailer=None) -> bool:
    """Mail the owners that the data is gone, then delete the memberships and stamp
    `owners_notified_at`. When a mail fails, everything stays for the next daily run (an owner
    already mailed may get it again); after NOTICE_GIVE_UP the memberships go regardless.
    True when finished."""
    async with tenant_session(db, institution_id) as s:
        row = (
            await s.execute(
                select(Institution.name, Institution.data_deleted_at, Institution.owners_notified_at).where(
                    Institution.id == institution_id
                )
            )
        ).one()
        if row.data_deleted_at is None or row.owners_notified_at is not None:
            return row.owners_notified_at is not None
        owners = list(
            (
                await s.execute(
                    select(User.email)
                    .join(Membership, Membership.user_id == User.id)
                    .where(Membership.institution_id == institution_id, Membership.role == "owner")
                )
            ).scalars()
        )
        overdue = (await s.scalar(select(func.now()))) - row.data_deleted_at >= NOTICE_GIVE_UP
    told, failed = 0, 0
    for owner in owners:
        if mailer is None:
            failed += 1
            continue
        try:
            await mailer.send(contract_data_deleted_message(to=owner, institution_name=row.name or "-"))
            told += 1
        except Exception as error:  # noqa: BLE001 - retried next run, logged without the address
            failed += 1
            logger.error("contract_end_notice_failed error=%s", type(error).__name__)
    if failed and not overdue:
        logger.warning("contract_end_notice_retry owners=%d failed=%d", len(owners), failed)
        return False
    async with tenant_session(db, institution_id) as s:
        if not await _ended(s, institution_id):
            raise RuntimeError("institution is not ended")
        memberships = (await s.execute(text(_delete("memberships")), {"iid": institution_id, "n": 1_000_000})).rowcount
        public_id = (
            await s.execute(
                update(Institution)
                .where(Institution.id == institution_id, Institution.owners_notified_at.is_(None))
                .values(owners_notified_at=text("now()"))
                .returning(Institution.public_id)
            )
        ).scalar_one_or_none()
        if public_id is not None:
            await audit_record(
                s,
                institution_id=institution_id,
                actor_type="system",
                actor_id=None,
                action="institution.owners_notified",
                target=public_id,
                metadata={"memberships": int(memberships or 0), "owners_notified": told, "failed": failed},
                ip_hash=None,
            )
    logger.info("contract_end_finished owners_notified=%d failed=%d", told, failed)
    return True


async def purge_ended(
    db: Database, store=None, mailer=None, *, window: timedelta = EXPORT_WINDOW, budget: timedelta = BUDGET
) -> int:
    """The daily job: every institution whose window is over is emptied, stamped and its owners
    told. The budget is shared fairly: each due institution gets an equal slice of what is
    left, so one large tenant never holds the others past their deadline. One that fails does
    not stop the others; the job fails after all were tried."""
    async with unscoped_session(db) as s:
        due = list(
            (await s.execute(text("SELECT ended_institutions_due(:days)"), {"days": max(1, window.days)})).scalars()
        )
    end = time.monotonic() + budget.total_seconds()
    total, failed, partial = 0, 0, False
    for n, institution_id in enumerate(due):
        share = (end - time.monotonic()) / (len(due) - n)
        try:
            gone = await purge_institution(db, institution_id, store, deadline=time.monotonic() + share)
            total += gone
            if isinstance(gone, Partial):
                partial = True  # the rest next run
                continue
            await stamp(db, institution_id)
            if not await notify(db, institution_id, mailer):
                partial = True  # a notice is pending: the backlog alarm fires if it lasts
        except Exception as error:  # noqa: BLE001 - the others still run; the job fails below
            failed += 1
            logger.error("contract_end_purge_failed error=%s", type(error).__name__)
    if failed:
        raise RuntimeError(f"{failed} institution(s) not purged")
    return Partial(total) if partial else total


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
