"""Content model: bots, sources, documents, document versions, chunks, jobs (Spec 01 §5.2-5.3, ING-001, ARC-011).

Every table is a tenant table: `institution_id NOT NULL`, RLS enabled and
forced, tenant policy for the app role, full access for maintenance.

Parent links are composite foreign keys `(parent_id, institution_id)` onto a
`UNIQUE (id, institution_id)` of the parent. A foreign key check does not go
through RLS, so a plain `bot_id` reference could tie one institution's row to
another institution's bot; the composite key makes that impossible.

`chunks.tsv` and `chunks.tsv_folded` are generated columns: the Turkish full
text index over the context header and text, and the `simple` index over the
folded text (ING-036, ING-037). Platform collections (ARC-024, ING-110) keep
`bot_id` NULL, which only the platform tenant may do; their read policy for
bots that enable them comes with ING-111.

Support scope (decision record 2026-12-07-destek-erisim-izinleri): a support
session opened for `metadata` sets `app.support_scope = 'metadata'`, and
`app_content_readable()` then hides document content (`document_versions`,
`chunks`) at the policy level, whatever the handler queries. Bot, source and
document headers are metadata and stay visible. With no scope set, content is
readable only by a member of the institution or a session without a user
(workers), so a staff tenant session opened any other way reads none of it.

`bot_id` is carried down source -> document -> version, and chunks and jobs
link to a version through `(version, institution, bot)`: a chunk can only
belong to the bot that owns its document. A NULL bot_id (platform collections
only) skips those keys; the plain `(parent, institution)` keys still hold.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "008"
down_revision = "007"
branch_labels = None
depends_on = None

PLATFORM = "00000000-0000-7000-8000-000000000001"

UPGRADE = rf"""
CREATE TABLE IF NOT EXISTS bots (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    name varchar(120) NOT NULL,
    slug varchar(63) NOT NULL,
    description text NOT NULL DEFAULT '',
    topic_profile text NOT NULL DEFAULT '',
    sample_questions text[] NOT NULL DEFAULT '{{}}',
    languages text[] NOT NULL DEFAULT '{{tr}}',
    status varchar(16) NOT NULL DEFAULT 'draft',
    content_version integer NOT NULL DEFAULT 0,
    published_version integer,
    settings jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    profile_embedding vector(768),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_bots PRIMARY KEY (id),
    CONSTRAINT uq_bots_public_id UNIQUE (public_id),
    CONSTRAINT uq_bots_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT uq_bots_institution_id_slug UNIQUE (institution_id, slug),
    CONSTRAINT fk_bots_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT ck_bots_status CHECK (status IN ('draft', 'published', 'paused')),
    CONSTRAINT ck_bots_content_version CHECK (content_version >= 0)
);

CREATE TABLE IF NOT EXISTS sources (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid,
    kind varchar(16) NOT NULL,
    tier smallint NOT NULL,
    title varchar(300) NOT NULL,
    status varchar(16) NOT NULL DEFAULT 'pending',
    external_id varchar(200),
    approved_at timestamptz,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_sources PRIMARY KEY (id),
    CONSTRAINT uq_sources_public_id UNIQUE (public_id),
    CONSTRAINT uq_sources_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT uq_sources_id_institution_id_bot_id UNIQUE (id, institution_id, bot_id),
    CONSTRAINT fk_sources_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_sources_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_sources_created_by_users FOREIGN KEY (created_by)
        REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT ck_sources_kind CHECK (kind IN ('file', 'note', 'crawl_section', 'push')),
    CONSTRAINT ck_sources_tier CHECK (tier BETWEEN 1 AND 4),
    CONSTRAINT ck_sources_status CHECK (status IN ('pending', 'active', 'disabled')),
    CONSTRAINT ck_sources_platform_collection CHECK (
        bot_id IS NOT NULL OR institution_id = '{PLATFORM}'::uuid
    )
);
-- NULLS NOT DISTINCT: platform collections (bot_id NULL) are deduplicated as well.
CREATE UNIQUE INDEX IF NOT EXISTS uq_sources_external_id
    ON sources (institution_id, bot_id, external_id) NULLS NOT DISTINCT WHERE external_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_sources_bot_id ON sources (bot_id);

CREATE TABLE IF NOT EXISTS documents (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    source_id uuid NOT NULL,
    bot_id uuid,
    title varchar(300) NOT NULL,
    original_filename varchar(255),
    external_url text,
    content_type varchar(8) NOT NULL,
    language varchar(8),
    published_at timestamptz,
    is_announcement boolean NOT NULL DEFAULT false,
    pinned boolean NOT NULL DEFAULT false,
    expires_at timestamptz,
    current_version_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_documents PRIMARY KEY (id),
    CONSTRAINT uq_documents_public_id UNIQUE (public_id),
    CONSTRAINT uq_documents_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT uq_documents_id_institution_id_bot_id UNIQUE (id, institution_id, bot_id),
    CONSTRAINT fk_documents_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_documents_source_id_institution_id_sources FOREIGN KEY (source_id, institution_id)
        REFERENCES sources (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_documents_source_bot FOREIGN KEY (source_id, institution_id, bot_id)
        REFERENCES sources (id, institution_id, bot_id) ON DELETE CASCADE,
    CONSTRAINT ck_documents_platform_collection CHECK (
        bot_id IS NOT NULL OR institution_id = '{PLATFORM}'::uuid
    ),
    CONSTRAINT ck_documents_content_type CHECK (content_type IN ('pdf', 'docx', 'txt', 'md', 'html', 'note'))
);
CREATE INDEX IF NOT EXISTS ix_documents_source_id ON documents (source_id);
CREATE INDEX IF NOT EXISTS ix_documents_current_version_id ON documents (current_version_id);

CREATE TABLE IF NOT EXISTS document_versions (
    id uuid NOT NULL,
    institution_id uuid NOT NULL,
    document_id uuid NOT NULL,
    bot_id uuid,
    version_no integer NOT NULL,
    storage_key varchar(255),
    sha256 varchar(64) NOT NULL,
    byte_size bigint NOT NULL,
    status varchar(16) NOT NULL DEFAULT 'pending',
    error_code varchar(32),
    parser_version varchar(32),
    page_count integer,
    quality jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    parsed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_document_versions PRIMARY KEY (id),
    CONSTRAINT uq_document_versions_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT uq_document_versions_id_institution_id_bot_id UNIQUE (id, institution_id, bot_id),
    CONSTRAINT uq_document_versions_id_document_id_institution_id UNIQUE (id, document_id, institution_id),
    CONSTRAINT uq_document_versions_document_id_version_no UNIQUE (document_id, version_no),
    CONSTRAINT fk_document_versions_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_document_versions_document_id_institution_id_documents FOREIGN KEY (document_id, institution_id)
        REFERENCES documents (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_document_versions_document_bot FOREIGN KEY (document_id, institution_id, bot_id)
        REFERENCES documents (id, institution_id, bot_id) ON DELETE CASCADE,
    CONSTRAINT ck_document_versions_platform_collection CHECK (
        bot_id IS NOT NULL OR institution_id = '{PLATFORM}'::uuid
    ),
    CONSTRAINT ck_document_versions_status CHECK (status IN ('pending', 'ready', 'failed')),
    CONSTRAINT ck_document_versions_version_no CHECK (version_no >= 1),
    CONSTRAINT ck_document_versions_byte_size CHECK (byte_size >= 0),
    CONSTRAINT ck_document_versions_sha256 CHECK (sha256 ~ '^[0-9a-f]{{64}}$')
);
-- The current version is one of this document's own versions.
ALTER TABLE documents DROP CONSTRAINT IF EXISTS fk_documents_current_version;
ALTER TABLE documents ADD CONSTRAINT fk_documents_current_version
    FOREIGN KEY (current_version_id, id, institution_id) REFERENCES document_versions (id, document_id, institution_id)
    ON DELETE SET NULL (current_version_id);

CREATE TABLE IF NOT EXISTS chunks (
    id uuid NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid,
    document_version_id uuid NOT NULL,
    ordinal integer NOT NULL,
    heading_path text[] NOT NULL DEFAULT '{{}}',
    context_header text NOT NULL DEFAULT '',
    article_no varchar(32),
    page_from integer,
    page_to integer,
    text text NOT NULL,
    text_folded text NOT NULL,
    token_count integer NOT NULL,
    content_sha varchar(64) NOT NULL,
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('turkish'::regconfig, context_header || ' ' || text)) STORED,
    tsv_folded tsvector GENERATED ALWAYS AS (to_tsvector('simple'::regconfig, text_folded)) STORED,
    embedding vector(768),
    embedding_model varchar(80),
    tier smallint NOT NULL,
    published_at timestamptz,
    expires_at timestamptz,
    pinned boolean NOT NULL DEFAULT false,
    is_active boolean NOT NULL DEFAULT false,
    flags text[] NOT NULL DEFAULT '{{}}',
    review_status varchar(16) NOT NULL DEFAULT 'none',
    attrs jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_chunks PRIMARY KEY (id),
    CONSTRAINT uq_chunks_document_version_id_ordinal UNIQUE (document_version_id, ordinal),
    CONSTRAINT fk_chunks_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_chunks_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_chunks_document_version_id_institution_id_document_versions FOREIGN KEY (document_version_id, institution_id)
        REFERENCES document_versions (id, institution_id) ON DELETE CASCADE,
    -- The chunk's bot is its document's bot (bot_id is carried down source -> document -> version).
    CONSTRAINT fk_chunks_version_bot FOREIGN KEY (document_version_id, institution_id, bot_id)
        REFERENCES document_versions (id, institution_id, bot_id) ON DELETE CASCADE,
    CONSTRAINT ck_chunks_tier CHECK (tier BETWEEN 1 AND 4),
    CONSTRAINT ck_chunks_review_status CHECK (review_status IN ('none', 'pending', 'approved', 'rejected')),
    CONSTRAINT ck_chunks_pages CHECK (page_from IS NULL OR page_to IS NULL OR page_from <= page_to),
    CONSTRAINT ck_chunks_token_count CHECK (token_count >= 0),
    CONSTRAINT ck_chunks_content_sha CHECK (content_sha ~ '^[0-9a-f]{{64}}$'),
    CONSTRAINT ck_chunks_embedding_model CHECK ((embedding IS NULL) = (embedding_model IS NULL)),
    -- A flagged chunk stays out of search until reviewed (ING-041).
    CONSTRAINT ck_chunks_review_before_active CHECK (NOT is_active OR review_status IN ('none', 'approved')),
    CONSTRAINT ck_chunks_platform_collection CHECK (
        bot_id IS NOT NULL OR institution_id = '{PLATFORM}'::uuid
    )
);
CREATE INDEX IF NOT EXISTS ix_chunks_embedding ON chunks
    USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
CREATE INDEX IF NOT EXISTS ix_chunks_tsv ON chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS ix_chunks_tsv_folded ON chunks USING gin (tsv_folded);
CREATE INDEX IF NOT EXISTS ix_chunks_bot_id_active ON chunks (bot_id) WHERE is_active;
CREATE INDEX IF NOT EXISTS ix_chunks_content_sha ON chunks (content_sha);

CREATE TABLE IF NOT EXISTS jobs (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid,
    document_version_id uuid,
    kind varchar(16) NOT NULL,
    state varchar(16) NOT NULL DEFAULT 'queued',
    error_code varchar(32),
    progress jsonb NOT NULL DEFAULT '{{}}'::jsonb,
    attempts integer NOT NULL DEFAULT 0,
    locked_until timestamptz,
    created_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    CONSTRAINT pk_jobs PRIMARY KEY (id),
    CONSTRAINT uq_jobs_public_id UNIQUE (public_id),
    CONSTRAINT fk_jobs_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_jobs_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_jobs_document_version_id_institution_id_document_versions FOREIGN KEY (document_version_id, institution_id)
        REFERENCES document_versions (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_jobs_version_bot FOREIGN KEY (document_version_id, institution_id, bot_id)
        REFERENCES document_versions (id, institution_id, bot_id) ON DELETE CASCADE,
    CONSTRAINT fk_jobs_created_by_users FOREIGN KEY (created_by)
        REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT ck_jobs_kind CHECK (kind IN ('ingest', 'reembed', 'delete')),
    CONSTRAINT ck_jobs_state CHECK (state IN ('queued', 'sniffing', 'parsing', 'chunking', 'scanning',
                                              'embedding', 'indexing', 'done', 'failed')),
    CONSTRAINT ck_jobs_error_code CHECK (error_code IS NULL OR error_code IN (
        'unsupported_type', 'too_large', 'too_many_pages', 'archive_bomb', 'encrypted_pdf', 'parse_timeout',
        'ocr_failed', 'empty_document', 'injection_flagged', 'embedding_quota', 'internal')),
    -- failed <=> a hard error code; injection_flagged is a warning a finished job may carry.
    CONSTRAINT ck_jobs_failed_has_code CHECK (
        (state = 'failed') = (error_code IS NOT NULL AND error_code <> 'injection_flagged')
    ),
    CONSTRAINT ck_jobs_attempts CHECK (attempts >= 0)
);
CREATE INDEX IF NOT EXISTS ix_jobs_state_locked_until ON jobs (state, locked_until);
CREATE INDEX IF NOT EXISTS ix_jobs_document_version_id ON jobs (document_version_id);
CREATE INDEX IF NOT EXISTS ix_jobs_institution_id_created_at ON jobs (institution_id, created_at);
CREATE INDEX IF NOT EXISTS ix_jobs_bot_id_created_at ON jobs (bot_id, created_at);

-- Support scope ----------------------------------------------------------------
CREATE OR REPLACE FUNCTION app_content_readable() RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT CASE coalesce(current_setting('app.support_scope', true), '')
        WHEN 'content' THEN true
        -- No scope set: readable for a member of the institution or a session without a user
        -- (workers). A staff member who is not a member reads no content unless a support
        -- session opened for content says so: fail closed.
        WHEN '' THEN app_current_user() IS NULL OR EXISTS (
            SELECT 1 FROM memberships m
             WHERE m.user_id = app_current_user() AND m.institution_id = app_current_institution())
        ELSE false
    END
$$;
REVOKE ALL ON FUNCTION app_content_readable() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_content_readable() TO justbot_app, justbot_maint;

-- Row-level security ----------------------------------------------------------
ALTER TABLE bots ENABLE ROW LEVEL SECURITY;
ALTER TABLE bots FORCE ROW LEVEL SECURITY;
ALTER TABLE sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE sources FORCE ROW LEVEL SECURITY;
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;
ALTER TABLE document_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_versions FORCE ROW LEVEL SECURITY;
ALTER TABLE chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE chunks FORCE ROW LEVEL SECURITY;
ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;

DO $$
DECLARE t text; fence text;
BEGIN
    FOREACH t IN ARRAY ARRAY['bots', 'sources', 'documents', 'document_versions', 'chunks', 'jobs'] LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_tenant', t);
        fence := 'institution_id = app_current_institution()';
        IF t IN ('document_versions', 'chunks') THEN
            fence := fence || ' AND (SELECT app_content_readable())';  -- evaluated once per statement
        END IF;
        EXECUTE format('CREATE POLICY %I ON %I FOR ALL TO justbot_app USING (%s) WITH CHECK (%s)',
                       t || '_tenant', t, fence, fence);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_maint', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR ALL TO justbot_maint USING (true) WITH CHECK (true)', t || '_maint', t);
    END LOOP;
END
$$;

-- Privileges: least privilege, column-level UPDATE (identity and tenant columns never change)
REVOKE ALL ON bots, sources, documents, document_versions, chunks, jobs FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON bots, sources, documents, document_versions, chunks, jobs TO justbot_app;
GRANT UPDATE (name, slug, description, topic_profile, sample_questions, languages, status, content_version,
              published_version, settings, profile_embedding, updated_at) ON bots TO justbot_app;
GRANT UPDATE (tier, title, status, approved_at, updated_at) ON sources TO justbot_app;
GRANT UPDATE (title, language, published_at, is_announcement, pinned, expires_at, current_version_id, updated_at)
    ON documents TO justbot_app;
GRANT UPDATE (storage_key, status, error_code, parser_version, page_count, quality, parsed_at)
    ON document_versions TO justbot_app;
GRANT UPDATE (embedding, embedding_model, tier, published_at, expires_at, pinned, is_active, flags, review_status, attrs)
    ON chunks TO justbot_app;
GRANT UPDATE (state, error_code, progress, attempts, locked_until, updated_at, finished_at) ON jobs TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON bots, sources, documents, document_versions, chunks, jobs TO justbot_maint;
"""

DOWNGRADE = r"""
DROP TABLE IF EXISTS jobs;
DROP TABLE IF EXISTS chunks;
ALTER TABLE IF EXISTS documents DROP CONSTRAINT IF EXISTS fk_documents_current_version;
DROP TABLE IF EXISTS document_versions;
DROP TABLE IF EXISTS documents;
DROP TABLE IF EXISTS sources;
DROP TABLE IF EXISTS bots;
DROP FUNCTION IF EXISTS app_content_readable();
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
