"""Shared legislation collections (ING-110 to ING-112, ARC-024).

The platform keeps them; a bot turns one on or off. Turning on or off raises the bot's content
version (cached answers and the bot's profile follow). A tenant reads the collection's rows only
through the read policies of migration 029, and only those of collections one of its bots turned
on; it writes none of them.

New content reaches a collection through `import_document`, the maintenance role's: a document
version of the platform tenant and its ingest job, which the worker's recovery loop runs. Indexing
it raises the content version of every bot that reads the collection (`collection_changed`).
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.clock import Clock
from app.db import Database, tenant_session
from app.errors import ProblemError
from app.ids import PLATFORM_INSTITUTION_ID, is_public_id, public_id, uuid7
from app.models import BotCollection, Collection, Document, DocumentVersion, Source
from app.providers.object_store import ObjectStore, new_key
from app.services.audit.chain import record as audit_record
from app.services.content.bots import EDITOR_UP, BotService, clean_text
from app.services.content.documents import _bot_id
from app.services.content.jobs import create_job
from app.services.content.sniff import SniffRejected, Sniffer, check_extension
from app.services.content.sources import clean_filename, title_from
from app.services.content.storage import remove_objects
from app.services.content.vocabulary import content_changed, lock_bot
from app.services.identity.members import TenantPrincipal

COLLECTION_TIER = 1  # official legislation
_KEY_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


def valid_key(key: str) -> bool:
    """The database's check (`^[a-z0-9][a-z0-9-]{1,63}$`), before anything is stored."""
    return 2 <= len(key) <= 64 and set(key) <= _KEY_CHARS and key[0] != "-"


def valid_official_url(url: str) -> bool:
    return url.startswith("https://") and len(url) <= 2000 and url.isprintable() and " " not in url


@dataclass(frozen=True)
class CollectionView:
    public_id: str
    name: str
    description: str
    official_url: str
    effective_date: date | None
    documents: int
    updated_at: datetime
    enabled: bool


def _not_found() -> ProblemError:
    return ProblemError(404, "not_found")


class CollectionService:
    def __init__(self, db: Database, clock: Clock) -> None:
        self._db = db
        self._clock = clock

    async def list(self, ctx: TenantPrincipal, bot_public_id: str) -> list[CollectionView]:
        """The platform's active collections, each with whether this bot reads it."""
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            enabled = set(
                await s.scalars(
                    select(BotCollection.collection_id).where(
                        BotCollection.institution_id == ctx.institution_id, BotCollection.bot_id == bot_id
                    )
                )
            )
            # The document count needs the platform's rows, which only a collection turned on
            # lets a tenant see: counted for those, unknown (0) for the rest.
            counts = dict(
                (
                    await s.execute(
                        select(Collection.id, func.count(Document.id))
                        .join(Document, Document.source_id == Collection.source_id)
                        .where(Collection.id.in_(enabled) if enabled else Collection.id.is_(None))
                        .group_by(Collection.id)
                    )
                ).all()
            )
            rows = (
                await s.execute(select(Collection).where(Collection.status == "active").order_by(Collection.name, Collection.id))
            ).scalars()
            return [
                CollectionView(
                    public_id=c.public_id,
                    name=c.name,
                    description=c.description,
                    official_url=c.official_url,
                    effective_date=c.effective_date,
                    documents=counts.get(c.id, 0),
                    updated_at=c.updated_at,
                    enabled=c.id in enabled,
                )
                for c in rows
            ]

    async def set_enabled(
        self, ctx: TenantPrincipal, bot_public_id: str, collection_public_id: str, *, enabled: bool, ip_hash: str | None
    ) -> None:
        """Turn a collection on or off for a bot (ING-111); doing what is already so changes nothing."""
        if not is_public_id(collection_public_id, "col"):
            raise _not_found()
        async with tenant_session(self._db, ctx.institution_id, user_id=ctx.user_id) as s:
            await BotService._lock(s, ctx, EDITOR_UP)
            bot_id = await _bot_id(s, ctx.institution_id, bot_public_id)
            await lock_bot(s, ctx.institution_id, bot_id)
            collection_id = await s.scalar(
                select(Collection.id).where(Collection.public_id == collection_public_id, Collection.status == "active")
            )
            if collection_id is None:
                raise _not_found()
            mine = (
                BotCollection.institution_id == ctx.institution_id,
                BotCollection.bot_id == bot_id,
                BotCollection.collection_id == collection_id,
            )
            if enabled:
                statement = (
                    insert(BotCollection)
                    .values(
                        institution_id=ctx.institution_id,
                        bot_id=bot_id,
                        collection_id=collection_id,
                        enabled_at=self._clock(),
                        enabled_by=ctx.user_id,
                    )
                    .on_conflict_do_nothing()
                    .returning(BotCollection.collection_id)
                )
                changed = (await s.execute(statement)).first() is not None
            else:
                changed = (await s.execute(delete(BotCollection).where(*mine).returning(BotCollection.collection_id))).first() is not None
            if not changed:
                return
            await content_changed(s, ctx.institution_id, bot_id)
            action = "collection.enabled" if enabled else "collection.disabled"
            await BotService._audit(s, ctx, action, collection_public_id, {"bot": bot_public_id}, ip_hash)


# --- the maintenance role's ----------------------------------------------------------------------


class CollectionImportError(Exception):
    """An operator error; the message is safe to print."""


@dataclass(frozen=True)
class Imported:
    collection_public_id: str
    document_public_id: str
    version_no: int
    job_public_id: str | None  # None: the same bytes are already the latest version


async def import_document(
    db: Database,
    store: ObjectStore,
    *,
    key: str,
    name: str,
    official_url: str,
    effective_date: date | None,
    filename: str,
    data: bytes,
    now: datetime,
) -> Imported:
    """Add a document (or its new version) to a collection, creating the collection the first time.
    `db` must connect as the maintenance role: only it writes platform rows (ARC-024)."""
    if not valid_key(key):
        raise CollectionImportError("key: 2-64 lower-case letters, digits and dashes")
    if not valid_official_url(official_url):
        raise CollectionImportError("official URL must be https")
    try:
        name = clean_text(name, min_length=1, max_length=200)
        filename = clean_filename(filename)
    except ProblemError:
        raise CollectionImportError("name or file name is not printable text") from None
    sniffer = Sniffer()
    try:
        sniffer.feed(data)
        content_type = sniffer.finish(filename)
        check_extension(filename, content_type)
    except SniffRejected as rejected:
        raise CollectionImportError(f"file refused: {rejected.code}") from None
    sha256 = hashlib.sha256(data).hexdigest()
    title = title_from(filename)
    storage_key = new_key(PLATFORM_INSTITUTION_ID)

    async def one() -> AsyncIterator[bytes]:
        yield data

    stored = await store.put(storage_key, PLATFORM_INSTITUTION_ID, one(), max_bytes=len(data))
    committed = False
    try:
        async with tenant_session(db, PLATFORM_INSTITUTION_ID) as s:
            collection = (await s.execute(select(Collection).where(Collection.key == key).with_for_update())).scalar_one_or_none()
            if collection is None:
                source_id = uuid7()
                s.add(
                    Source(
                        id=source_id,
                        public_id=public_id("src"),
                        institution_id=PLATFORM_INSTITUTION_ID,
                        bot_id=None,
                        kind="file",
                        tier=COLLECTION_TIER,
                        title=name,
                        status="active",
                        created_at=now,
                        updated_at=now,
                    )
                )
                await s.flush()
                collection = Collection(
                    id=uuid7(),
                    public_id=public_id("col"),
                    key=key,
                    name=name,
                    official_url=official_url,
                    effective_date=effective_date,
                    source_id=source_id,
                    created_at=now,
                    updated_at=now,
                )
                s.add(collection)
                await s.flush()
            else:
                await s.execute(
                    update(Collection)
                    .where(Collection.id == collection.id)
                    .values(name=name, official_url=official_url, effective_date=effective_date, updated_at=now)
                )
            document = (
                await s.execute(
                    select(Document)
                    .where(Document.source_id == collection.source_id, Document.title == title)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if document is not None:
                latest = (
                    await s.execute(
                        select(DocumentVersion.version_no, DocumentVersion.sha256, DocumentVersion.status)
                        .where(DocumentVersion.document_id == document.id)
                        .order_by(DocumentVersion.version_no.desc())
                        .limit(1)
                    )
                ).one_or_none()
                # The same bytes again: nothing to do, unless that version failed (then a retry).
                if latest is not None and latest.sha256 == sha256 and latest.status != "failed":
                    return Imported(collection.public_id, document.public_id, latest.version_no, None)
                if document.content_type != content_type:
                    raise CollectionImportError("a new version must keep the document's type")
                version_no = (latest.version_no if latest is not None else 0) + 1
            else:
                document = Document(
                    id=uuid7(),
                    public_id=public_id("doc"),
                    institution_id=PLATFORM_INSTITUTION_ID,
                    source_id=collection.source_id,
                    bot_id=None,
                    title=title,
                    original_filename=filename,
                    content_type=content_type,
                    external_url=official_url,
                    pinned=False,
                    created_at=now,
                    updated_at=now,
                )
                s.add(document)
                await s.flush()
                version_no = 1
            version_id = uuid7()
            s.add(
                DocumentVersion(
                    id=version_id,
                    institution_id=PLATFORM_INSTITUTION_ID,
                    document_id=document.id,
                    bot_id=None,
                    version_no=version_no,
                    storage_key=storage_key,
                    original_filename=filename,
                    sha256=stored.sha256,
                    byte_size=stored.size,
                    status="pending",
                    created_at=now,
                )
            )
            await s.flush()
            if version_no == 1:
                await s.execute(update(Document).where(Document.id == document.id).values(current_version_id=version_id))
            _, job_public = await create_job(
                s,
                institution_id=PLATFORM_INSTITUTION_ID,
                bot_id=None,
                kind="ingest",
                document_version_id=version_id,
                created_by=None,
                now=now,
            )
            await audit_record(
                s,
                institution_id=PLATFORM_INSTITUTION_ID,
                actor_type="system",
                actor_id="operator",
                action="collection.updated",
                target=collection.public_id,
                metadata={"document": document.public_id, "version": version_no},
            )
            result = Imported(collection.public_id, document.public_id, version_no, job_public)
        committed = True
        return result
    finally:
        if not committed:
            await remove_objects(store, PLATFORM_INSTITUTION_ID, [storage_key])
