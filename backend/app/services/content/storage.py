"""Stored files of removed content (decision record 2026-12-12-belge-silme-ve-depo-temizligi).

Deleting a document or a bot removes its rows in one transaction (out of search
at once) and then its files, after the commit: a file must never go while a row
may still name it. A file whose delete fails, or that an upload stored without
its rows committing, is an orphan; the worker's sweep removes every object no
document version names once it is older than `ORPHAN_AGE` (well past the
upload timeout, so an upload still writing its rows is never swept).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable
from datetime import timedelta

from sqlalchemy import select

from app.db import Database, tenant_session
from app.models import DocumentVersion
from app.providers.object_store import ObjectStore

logger = logging.getLogger(__name__)

ORPHAN_AGE = timedelta(hours=6)
LOOKUP_BATCH = 1_000


async def remove_objects(store: ObjectStore | None, institution_id: uuid.UUID, keys: Iterable[str]) -> int:
    """Delete the files of content whose rows are already gone; best effort (the sweep retries)."""
    if store is None:
        return 0
    removed = 0
    for key in keys:
        try:
            removed += bool(await asyncio.shield(store.delete(key, institution_id)))
        except Exception as error:  # noqa: BLE001 - left to the orphan sweep
            logger.warning("object_delete_failed error=%s", type(error).__name__)
    return removed


async def sweep_orphans(db: Database, store: ObjectStore, *, older_than: timedelta = ORPHAN_AGE) -> int:
    """Remove stale objects no document version of their institution names. Each institution's
    keys are checked in its own tenant session."""
    by_institution: dict[uuid.UUID, list[str]] = defaultdict(list)
    for institution_id, key in await store.stale_keys(older_than):
        by_institution[institution_id].append(key)
    removed = 0
    for institution_id, keys in by_institution.items():
        named: set[str] = set()
        async with tenant_session(db, institution_id) as s:
            for start in range(0, len(keys), LOOKUP_BATCH):
                part = keys[start : start + LOOKUP_BATCH]
                rows = await s.execute(
                    select(DocumentVersion.storage_key).where(
                        DocumentVersion.institution_id == institution_id, DocumentVersion.storage_key.in_(part)
                    )
                )
                named.update(rows.scalars())
        removed += await remove_objects(store, institution_id, (key for key in keys if key not in named))
    if removed:
        logger.info("orphan_objects_removed count=%d", removed)
    return removed


async def orphan_sweep_loop(db: Database, store: ObjectStore, *, every: timedelta) -> None:
    """The worker's periodic sweep; a failed round is logged and tried again next time."""
    while True:
        try:
            await sweep_orphans(db, store)
        except Exception as error:  # noqa: BLE001 - retried on the next round
            logger.warning("orphan_sweep_failed error=%s", type(error).__name__)
        await asyncio.sleep(every.total_seconds())
