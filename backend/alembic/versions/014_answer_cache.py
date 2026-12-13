"""Semantic answer cache (Spec 03 §8; RAG-070...RAG-074).

`answer_cache` is a tenant table with RLS forced, like every chat table (013).
A row is one answer to one standalone, masked question, keyed by
(bot, content_version, prompt_version, pipeline, model_id, language) and found by the
cosine distance of the question's embedding; the embedding model is part of
the key too, since vectors of two models are not comparable. A content change raises the
bot's `content_version`, so older rows stop matching at once (RAG-072); rows
are physically removed after `expires_at` (7 days) by `purge_answer_cache`,
which the worker calls in batches.

The app role reads and inserts; rows are never updated. A bot's rows go with
it by cascade.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "014"
down_revision = "013"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS answer_cache (
    id uuid NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    content_version integer NOT NULL,
    prompt_version varchar(40) NOT NULL,
    pipeline varchar(16) NOT NULL,
    model_id varchar(80) NOT NULL,
    embedding_model varchar(80) NOT NULL,
    language varchar(8) NOT NULL,
    question_masked text NOT NULL,
    embedding vector(768) NOT NULL,
    answer_text text NOT NULL,
    citations jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    CONSTRAINT pk_answer_cache PRIMARY KEY (id),
    CONSTRAINT fk_answer_cache_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_answer_cache_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT ck_answer_cache_language CHECK (language IN ('tr', 'en')),
    CONSTRAINT ck_answer_cache_version CHECK (content_version >= 0),
    CONSTRAINT ck_answer_cache_text CHECK (char_length(question_masked) <= 2000 AND char_length(answer_text) <= 8000),
    CONSTRAINT ck_answer_cache_citations CHECK (jsonb_typeof(citations) = 'array'),
    CONSTRAINT ck_answer_cache_expiry CHECK (expires_at > created_at)
);
CREATE INDEX IF NOT EXISTS ix_answer_cache_scope
    ON answer_cache (bot_id, content_version, prompt_version, pipeline, model_id, embedding_model, language);
CREATE INDEX IF NOT EXISTS ix_answer_cache_expires_at ON answer_cache (expires_at);

ALTER TABLE answer_cache ENABLE ROW LEVEL SECURITY;
ALTER TABLE answer_cache FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS answer_cache_tenant ON answer_cache;
CREATE POLICY answer_cache_tenant ON answer_cache FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS answer_cache_maint ON answer_cache;
CREATE POLICY answer_cache_maint ON answer_cache FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

REVOKE ALL ON answer_cache FROM PUBLIC;
GRANT SELECT, INSERT ON answer_cache TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON answer_cache TO justbot_maint;

-- FORCE RLS binds the owner role too: the definer below sees, and may delete, expired rows only.
DROP POLICY IF EXISTS answer_cache_owner_expired_read ON answer_cache;
CREATE POLICY answer_cache_owner_expired_read ON answer_cache FOR SELECT TO justbot_owner
    USING (expires_at <= now());
DROP POLICY IF EXISTS answer_cache_owner_expired_delete ON answer_cache;
CREATE POLICY answer_cache_owner_expired_delete ON answer_cache FOR DELETE TO justbot_owner
    USING (expires_at <= now());

-- Expired rows of every tenant, in bounded batches: the worker runs without a tenant. Deletes
-- only rows past their expiry; returns how many went.
CREATE OR REPLACE FUNCTION purge_answer_cache(p_limit integer) RETURNS integer
LANGUAGE sql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    WITH gone AS (
        DELETE FROM public.answer_cache
         WHERE id IN (
            SELECT id FROM public.answer_cache
             WHERE expires_at <= now()
             ORDER BY expires_at
             LIMIT least(greatest(p_limit, 0), 10000)
         )
        RETURNING 1
    )
    SELECT count(*)::integer FROM gone
$$;
REVOKE ALL ON FUNCTION purge_answer_cache(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION purge_answer_cache(integer) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS purge_answer_cache(integer);
DROP TABLE IF EXISTS answer_cache;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
