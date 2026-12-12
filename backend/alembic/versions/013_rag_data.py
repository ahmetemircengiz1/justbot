"""RAG data: conversations, messages, query traces and the bot vocabulary (Spec 01 §5.3-5.4).

Every table is a tenant table with RLS forced, linked to its parent through
composite `(parent, institution)` foreign keys like the content model (008).

- `conversations`: one per widget/hosted/API chat. `widget_id` stays a bare
  column until widgets exist (M6), which adds its foreign key. A conversation
  closes after 30 minutes without activity (RAG-020) and is deleted after
  `expires_at` (90 days).
- `messages`: only masked text (ARC-031); insert-only for the app role.
- `query_traces`: one per answered question (RAG-001); masked summaries,
  scores and stage timings, never raw user text. Insert-only.
- `bot_vocabulary`: folded terms of a bot's searchable chunks with the number
  of chunks that hold them, for the typo tolerance (RAG-031); a trigram index
  finds near terms. `bots.vocabulary_version` trails `content_version`; a worker
  loop rebuilds stale vocabularies outside the content transactions.
- A message carries its conversation's bot and a trace its message's bot, both
  enforced by composite keys, so per-bot reports cannot mix bots.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "013"
down_revision = "012"
branch_labels = None
depends_on = None

TABLES = ("conversations", "messages", "query_traces", "bot_vocabulary")

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS conversations (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    widget_id uuid,
    channel varchar(8) NOT NULL,
    anon_subject_hash varchar(64) NOT NULL,
    language varchar(8) NOT NULL DEFAULT 'tr',
    started_at timestamptz NOT NULL DEFAULT now(),
    last_activity_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    CONSTRAINT pk_conversations PRIMARY KEY (id),
    CONSTRAINT uq_conversations_public_id UNIQUE (public_id),
    CONSTRAINT uq_conversations_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT uq_conversations_id_institution_id_bot_id UNIQUE (id, institution_id, bot_id),
    CONSTRAINT fk_conversations_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_conversations_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT ck_conversations_channel CHECK (channel IN ('widget', 'hosted', 'api')),
    CONSTRAINT ck_conversations_language CHECK (language IN ('tr', 'en')),
    CONSTRAINT ck_conversations_subject CHECK (anon_subject_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_conversations_public_id CHECK (public_id ~ '^cnv_[0-9A-Za-z]{22}$'),
    CONSTRAINT ck_conversations_expiry CHECK (expires_at > started_at)
);
CREATE INDEX IF NOT EXISTS ix_conversations_bot_id ON conversations (bot_id);
CREATE INDEX IF NOT EXISTS ix_conversations_expires_at ON conversations (expires_at);

CREATE TABLE IF NOT EXISTS messages (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    conversation_id uuid NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    role varchar(10) NOT NULL,
    text_masked text NOT NULL,
    citations jsonb NOT NULL DEFAULT '[]'::jsonb,
    refusal_reason varchar(24),
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_messages PRIMARY KEY (id),
    CONSTRAINT uq_messages_public_id UNIQUE (public_id),
    CONSTRAINT uq_messages_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT uq_messages_id_institution_id_bot_id UNIQUE (id, institution_id, bot_id),
    CONSTRAINT fk_messages_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_messages_conversation_id_institution_id_conversations FOREIGN KEY (conversation_id, institution_id)
        REFERENCES conversations (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_messages_conversation_bot FOREIGN KEY (conversation_id, institution_id, bot_id)
        REFERENCES conversations (id, institution_id, bot_id) ON DELETE CASCADE,
    CONSTRAINT ck_messages_role CHECK (role IN ('user', 'assistant')),
    CONSTRAINT ck_messages_text CHECK (char_length(text_masked) <= 8000),
    CONSTRAINT ck_messages_citations CHECK (jsonb_typeof(citations) = 'array'),
    CONSTRAINT ck_messages_refusal CHECK (
        refusal_reason IS NULL OR (role = 'assistant' AND refusal_reason IN (
            'low_relevance', 'model_no_answer', 'grounding_failed', 'out_of_scope', 'input_guard',
            'output_guard', 'search_only'))),
    CONSTRAINT ck_messages_public_id CHECK (public_id ~ '^msg_[0-9A-Za-z]{22}$')
);
CREATE INDEX IF NOT EXISTS ix_messages_conversation_id_created_at ON messages (conversation_id, created_at);

CREATE TABLE IF NOT EXISTS query_traces (
    id uuid NOT NULL,
    message_id uuid NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    pipeline_j varchar(4) NOT NULL,
    query_class_i varchar(4),
    router_confidence real,
    cache_hit boolean NOT NULL DEFAULT false,
    retrieved jsonb NOT NULL DEFAULT '[]'::jsonb,
    rerank_scores jsonb NOT NULL DEFAULT '[]'::jsonb,
    prompt_version varchar(40),
    model_id varchar(80),
    tokens_in integer NOT NULL DEFAULT 0,
    tokens_out integer NOT NULL DEFAULT 0,
    cost_micro_usd bigint NOT NULL DEFAULT 0,
    timings_ms jsonb NOT NULL DEFAULT '{}'::jsonb,
    flags text[] NOT NULL DEFAULT '{}',
    guard_flags text[] NOT NULL DEFAULT '{}',
    ttft_ms integer,
    total_ms integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_query_traces PRIMARY KEY (id),
    CONSTRAINT uq_query_traces_message_id UNIQUE (message_id),
    CONSTRAINT fk_query_traces_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_query_traces_message_id_institution_id_messages FOREIGN KEY (message_id, institution_id)
        REFERENCES messages (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_query_traces_message_bot FOREIGN KEY (message_id, institution_id, bot_id)
        REFERENCES messages (id, institution_id, bot_id) ON DELETE CASCADE,
    CONSTRAINT fk_query_traces_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT ck_query_traces_pipeline CHECK (pipeline_j IN ('j0', 'j1', 'j2', 'j3', 'j5')),
    CONSTRAINT ck_query_traces_class CHECK (query_class_i IS NULL OR query_class_i IN ('i1', 'i2', 'i3', 'i4', 'i5', 'i6')),
    CONSTRAINT ck_query_traces_confidence CHECK (router_confidence IS NULL OR router_confidence BETWEEN 0 AND 1),
    CONSTRAINT ck_query_traces_counts CHECK (
        tokens_in >= 0 AND tokens_out >= 0 AND cost_micro_usd >= 0 AND total_ms >= 0
        AND (ttft_ms IS NULL OR ttft_ms >= 0)),
    CONSTRAINT ck_query_traces_json CHECK (
        jsonb_typeof(retrieved) = 'array' AND jsonb_typeof(rerank_scores) = 'array' AND jsonb_typeof(timings_ms) = 'object')
);
CREATE INDEX IF NOT EXISTS ix_query_traces_bot_id_created_at ON query_traces (bot_id, created_at);

CREATE TABLE IF NOT EXISTS bot_vocabulary (
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    term_folded varchar(64) NOT NULL,
    frequency integer NOT NULL,
    CONSTRAINT pk_bot_vocabulary PRIMARY KEY (bot_id, term_folded),
    CONSTRAINT fk_bot_vocabulary_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_bot_vocabulary_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT ck_bot_vocabulary_term CHECK (char_length(term_folded) BETWEEN 2 AND 64),
    CONSTRAINT ck_bot_vocabulary_frequency CHECK (frequency > 0)
);
CREATE INDEX IF NOT EXISTS ix_bot_vocabulary_trgm ON bot_vocabulary USING gin (term_folded gin_trgm_ops);

ALTER TABLE bots ADD COLUMN IF NOT EXISTS vocabulary_version integer NOT NULL DEFAULT 0;
GRANT UPDATE (vocabulary_version) ON bots TO justbot_app;

-- bots is under FORCE RLS, which binds the owner role too: the definer below sees only bots
-- whose vocabulary is behind, and only reads them.
DROP POLICY IF EXISTS bots_owner_stale_vocabulary ON bots;
CREATE POLICY bots_owner_stale_vocabulary ON bots FOR SELECT TO justbot_owner
    USING (vocabulary_version <> content_version);

-- Workers rebuild a bot's vocabulary in its tenant session; this narrow function only names
-- the bots whose vocabulary is behind their content (ids, nothing else).
CREATE OR REPLACE FUNCTION stale_vocabularies(p_limit integer)
RETURNS TABLE (institution_id uuid, bot_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT b.institution_id, b.id
      FROM public.bots b
     WHERE b.vocabulary_version <> b.content_version
     ORDER BY b.updated_at, b.id
     LIMIT least(greatest(p_limit, 0), 1000)
$$;
REVOKE ALL ON FUNCTION stale_vocabularies(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION stale_vocabularies(integer) TO justbot_app;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['conversations', 'messages', 'query_traces', 'bot_vocabulary'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_tenant', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR ALL TO justbot_app USING (institution_id = app_current_institution())'
                       ' WITH CHECK (institution_id = app_current_institution())', t || '_tenant', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_maint', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR ALL TO justbot_maint USING (true) WITH CHECK (true)', t || '_maint', t);
    END LOOP;
END
$$;

-- Least privilege: messages and traces are written once and never deleted by the app (expiry is
-- a maintenance job; a deleted bot takes its rows by cascade). A conversation only moves its
-- activity time; the vocabulary is rebuilt whole.
REVOKE ALL ON conversations, messages, query_traces, bot_vocabulary FROM PUBLIC;
GRANT SELECT, INSERT ON conversations, messages, query_traces TO justbot_app;
GRANT SELECT, INSERT, DELETE ON bot_vocabulary TO justbot_app;
GRANT UPDATE (last_activity_at) ON conversations TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON conversations, messages, query_traces, bot_vocabulary TO justbot_maint;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS stale_vocabularies(integer);
DROP POLICY IF EXISTS bots_owner_stale_vocabulary ON bots;
ALTER TABLE bots DROP COLUMN IF EXISTS vocabulary_version;
DROP TABLE IF EXISTS bot_vocabulary;
DROP TABLE IF EXISTS query_traces;
DROP TABLE IF EXISTS messages;
DROP TABLE IF EXISTS conversations;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
