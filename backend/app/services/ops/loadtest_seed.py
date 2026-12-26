"""The load test's institution (EVL-080, #170): one active institution with a published bot,
a handful of chunks a question about fees retrieves, and a widget whose publishable key the
load client uses. Local/test with the load fakes only: it refuses anywhere else.

Runs as the maintenance role (`manage.py loadtest-seed`); the key is printed once, to the
operator's terminal, like an invite link.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass

from sqlalchemy import text

from app.config import Environment, Settings
from app.db import Database, unscoped_session
from app.ids import public_id
from app.providers.load import LoadEmbedding
from app.services.content.embedding import embedding_label
from app.services.text.normalize import fold
from app.services.widgets.keys import PublishableKeys

CHUNKS = (
    ("Harç ücretleri", "Lisans programlarında ikinci öğretim harç ücreti dönem başına 1500 TL'dir ve kayıt haftasında ödenir."),
    ("Burs başvurusu", "Burs başvuruları her yıl Ekim ayının ilk iki haftasında öğrenci bilgi sistemi üzerinden yapılır."),
    ("Yurt başvurusu", "Yurt başvuruları Ağustos ayında açılır; sonuçlar Eylül ayının ilk haftasında ilan edilir."),
    ("Ders kaydı", "Ders kayıtları akademik takvimde belirtilen haftada danışman onayı ile tamamlanır."),
    ("Sınav kuralları", "Ara sınavlara mazeretsiz girmeyen öğrenciye bütünleme hakkı verilmez."),
    ("Mezuniyet", "Mezuniyet için en az 240 AKTS kredisi ve 2,00 genel not ortalaması gerekir."),
)


@dataclass(frozen=True)
class Seeded:
    institution: str
    bot: str
    widget: str
    key: str


def check_allowed(settings: Settings) -> None:
    if settings.justbot_env not in (Environment.LOCAL, Environment.TEST):
        raise RuntimeError("the load test seed runs in local/test only")
    if settings.provider_mode != "fake" or settings.fake_profile != "load":
        raise RuntimeError("the load test seed needs PROVIDER_MODE=fake and FAKE_PROFILE=load")


async def seed(db: Database, settings: Settings, embed_origin: str) -> Seeded:
    check_allowed(settings)
    embedding = LoadEmbedding()
    label = embedding_label(embedding)
    tag = uuid.uuid4().hex[:8]
    iid, bot, source, document, version, widget = (uuid.uuid4() for _ in range(6))
    ids = {"inst": public_id("inst"), "bot": public_id("bot"), "wdg": public_id("wdg")}
    key, prefix, digest = PublishableKeys.from_settings(settings).new()
    async with unscoped_session(db) as s:
        run = lambda sql, **values: s.execute(text(sql), values)  # noqa: E731 - short local helper
        await run(
            "INSERT INTO institutions (id, public_id, name, slug, status) VALUES (:id, :pid, :name, :slug, 'active')",
            id=iid, pid=ids["inst"], name=f"Yük Testi {tag}", slug=f"yuk-testi-{tag}",
        )
        await run(
            "INSERT INTO bots (id, public_id, institution_id, name, slug, status) VALUES (:id, :pid, :iid, 'Öğrenci İşleri', :slug, 'published')",
            id=bot, pid=ids["bot"], iid=iid, slug=f"ogrenci-{tag}",
        )
        await run(
            "INSERT INTO sources (id, public_id, institution_id, bot_id, kind, tier, title) VALUES (:id, :pid, :iid, :bot, 'file', 2, 'Yönetmelik')",
            id=source, pid=public_id("src"), iid=iid, bot=bot,
        )
        await run(
            "INSERT INTO documents (id, public_id, institution_id, source_id, bot_id, title, original_filename, content_type)"
            " VALUES (:id, :pid, :iid, :source, :bot, 'Öğrenci Yönetmeliği', 'yonetmelik.pdf', 'pdf')",
            id=document, pid=public_id("doc"), iid=iid, source=source, bot=bot,
        )
        await run(
            "INSERT INTO document_versions (id, institution_id, document_id, bot_id, version_no, storage_key, sha256, byte_size, status)"
            " VALUES (:id, :iid, :doc, :bot, 1, :key, :sha, 10, 'ready')",
            id=version, iid=iid, doc=document, bot=bot, key=f"{iid}/{uuid.uuid4().hex}", sha=hashlib.sha256(tag.encode()).hexdigest(),
        )
        await run("UPDATE documents SET current_version_id = :v WHERE id = :d", v=version, d=document)
        for ordinal, (heading, body) in enumerate(CHUNKS):
            header = f"Öğrenci Yönetmeliği > {heading}"
            vector = embedding.vector(f"{header}\n{body}")
            await run(
                "INSERT INTO chunks (id, institution_id, bot_id, document_version_id, ordinal, heading_path, context_header,"
                " text, text_folded, token_count, content_sha, tier, is_active, embedding, embedding_model)"
                " VALUES (:id, :iid, :bot, :v, :n, :path, :header, :body, :folded, :tokens, :sha, 2, true,"
                " CAST(:vector AS vector), :label)",
                id=uuid.uuid4(), iid=iid, bot=bot, v=version, n=ordinal, path=[heading], header=header, body=body,
                folded=fold(f"{header}\n{body}"), tokens=len(body.split()),
                sha=hashlib.sha256(f"{header}\n{body}".encode()).hexdigest(),
                vector="[" + ",".join(f"{x:.6f}" for x in vector) + "]", label=label,
            )
        await run(
            "INSERT INTO widgets (id, public_id, institution_id, name, allowed_origins, key_prefix, key_hash, key_rotated_at)"
            " VALUES (:id, :pid, :iid, 'Yük testi', :origins, :prefix, :digest, now())",
            id=widget, pid=ids["wdg"], iid=iid, origins=[embed_origin], prefix=prefix, digest=digest,
        )
        await run(
            "INSERT INTO widget_bots (widget_id, institution_id, bot_id, position) VALUES (:w, :iid, :bot, 0)",
            w=widget, iid=iid, bot=bot,
        )
    return Seeded(ids["inst"], ids["bot"], ids["wdg"], key)
