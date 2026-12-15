"""Seed content rows (bot -> source -> document -> version -> chunk, job;
conversation -> message -> trace; a vocabulary term) straight into the database.

Used by the content-model tests and as tenant canary data in the isolation suite. Goes through the
superuser connection: it sets up state, it does not exercise the app's write path.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class SeededContent:
    bot: uuid.UUID
    bot_public: str
    source: uuid.UUID
    document: uuid.UUID
    version: uuid.UUID
    chunk: uuid.UUID
    job: uuid.UUID
    job_public: str = ""
    document_public: str = ""
    conversation: uuid.UUID | None = None
    message: uuid.UUID | None = None


def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def public(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:22]}"


async def seed_content(conn, iid: uuid.UUID, tag: str) -> SeededContent:
    bot, source, document, version, chunk, job = (uuid.uuid4() for _ in range(6))
    bot_public = public("bot")
    job_public = public("job")
    document_public = public("doc")
    await conn.execute(
        "INSERT INTO bots (id, public_id, institution_id, name, slug) VALUES ($1, $2, $3, $4, $5)",
        bot, bot_public, iid, f"{tag} bot", f"{tag.lower()}-bot",
    )
    await conn.execute(
        "INSERT INTO sources (id, public_id, institution_id, bot_id, kind, tier, title, external_id)"
        " VALUES ($1, $2, $3, $4, 'file', 2, $5, $6)",
        source, public("src"), iid, bot, f"{tag} source", f"{tag}-external",
    )
    await conn.execute(
        "INSERT INTO documents (id, public_id, institution_id, source_id, bot_id, title, original_filename, content_type)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7, 'pdf')",
        document, document_public, iid, source, bot, f"{tag} document", f"{tag}.pdf",
    )
    await conn.execute(
        "INSERT INTO document_versions (id, institution_id, document_id, bot_id, version_no, storage_key, sha256, byte_size, status)"
        " VALUES ($1, $2, $3, $4, 1, $5, $6, 10, 'ready')",
        version, iid, document, bot, f"{iid}/{uuid.uuid4().hex}", sha(tag),
    )
    await conn.execute("UPDATE documents SET current_version_id = $1 WHERE id = $2", version, document)
    body = f"MADDE 1 - {tag} canary text"
    await conn.execute(
        "INSERT INTO chunks (id, institution_id, bot_id, document_version_id, ordinal, heading_path, context_header,"
        " text, text_folded, token_count, content_sha, tier, is_active)"
        " VALUES ($1, $2, $3, $4, 0, $5, $6, $7, $8, 6, $9, 2, true)",
        chunk, iid, bot, version, [f"{tag} document"], f"{tag} document", body, body.lower(), sha(body),
    )
    await conn.execute(
        "INSERT INTO jobs (id, public_id, institution_id, bot_id, document_version_id, kind, state, finished_at)"
        " VALUES ($1, $2, $3, $4, $5, 'ingest', 'done', now())",
        job, job_public, iid, bot, version,
    )
    conversation, message = uuid.uuid4(), uuid.uuid4()
    await conn.execute(
        "INSERT INTO conversations (id, public_id, institution_id, bot_id, channel, anon_subject_hash, expires_at)"
        " VALUES ($1, $2, $3, $4, 'widget', $5, now() + interval '90 days')",
        conversation, public("cnv"), iid, bot, sha(f"{tag} subject"),
    )
    await conn.execute(
        "INSERT INTO messages (id, public_id, conversation_id, institution_id, bot_id, role, text_masked)"
        " VALUES ($1, $2, $3, $4, $5, 'user', $6)",
        message, public("msg"), conversation, iid, bot, f"{tag} canary question",
    )
    await conn.execute(
        "INSERT INTO query_traces (id, message_id, institution_id, bot_id, pipeline_j) VALUES ($1, $2, $3, $4, 'j2')",
        uuid.uuid4(), message, iid, bot,
    )
    await conn.execute(
        "INSERT INTO feedback (message_id, institution_id, bot_id, rating, reason_code, comment_masked)"
        " VALUES ($1, $2, $3, 'down', 'other', $4)",
        message, iid, bot, f"{tag} canary feedback",
    )
    await conn.execute(
        "INSERT INTO bot_vocabulary (institution_id, bot_id, term_folded, frequency) VALUES ($1, $2, $3, 1)",
        iid, bot, tag.lower()[:64],
    )
    await conn.execute(
        "INSERT INTO answer_cache (id, institution_id, bot_id, content_version, prompt_version, pipeline, model_id, embedding_model, language,"
        " question_masked, embedding, answer_text, expires_at)"
        " VALUES ($1, $2, $3, 0, 'answer.v1', 'j1', 'fake-llm-001', 'fake-embedding@768', 'tr', $4, $5::vector, $6, now() + interval '7 days')",
        uuid.uuid4(), iid, bot, f"{tag} canary question", "[" + ",".join(["0.03"] * 768) + "]", f"{tag} canary answer",
    )
    return SeededContent(
        bot, bot_public, source, document, version, chunk, job, job_public, document_public, conversation, message
    )
