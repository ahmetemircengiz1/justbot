"""Website crawling (#153, ING-070 to ING-095; decision record 2026-12-20-tarayici).

- `jobs` gets the `crawl` kind (`queued -> crawling -> done`) and its failure codes.
- `crawl_targets`: what is read for a bot, under one verified domain. Each target has one
  `crawl_section` source holding its pages, so an editor approves the target once (ING-093).
- `crawl_pages`: what the last visits saw of each URL, so an unchanged page costs nothing.
- `crawl_due` and `expired_announcements` name ids only: the worker holds no institution before
  it picks one. They take the worker's clock, as every other time the worker compares does.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "027"
down_revision = "026"
branch_labels = None
depends_on = None

_TRANSITION = r"""
CREATE OR REPLACE FUNCTION jobs_check_transition()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    path text[];
    here integer;
BEGIN
    IF NEW.state = OLD.state THEN
        RETURN NEW;
    END IF;
    path := CASE OLD.kind
        WHEN 'ingest' THEN ARRAY['queued', 'sniffing', 'parsing', 'chunking', 'scanning', 'embedding', 'indexing', 'done']
        WHEN 'reembed' THEN ARRAY['queued', 'embedding', 'indexing', 'done']
        WHEN 'delete' THEN ARRAY['queued', 'indexing', 'done']
        WHEN 'gate' THEN ARRAY['queued', 'evaluating', 'done']
        %s
    END;
    here := array_position(path, OLD.state);
    IF here IS NOT NULL AND OLD.state <> 'done' AND (
        NEW.state = 'failed'
        OR (NEW.state = 'queued' AND OLD.state <> 'queued')
        OR path[here + 1] = NEW.state
    ) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'job state change not allowed' USING ERRCODE = 'check_violation';
END
$$;
REVOKE ALL ON FUNCTION jobs_check_transition() FROM PUBLIC;
"""
_KINDS = "'ingest', 'reembed', 'delete', 'gate'"
_STATES = (
    "'queued', 'sniffing', 'parsing', 'chunking', 'scanning', 'embedding', 'indexing', 'done', 'failed', 'evaluating'"
)
_CODES = (
    "'unsupported_type', 'too_large', 'too_many_pages', 'archive_bomb', 'encrypted_pdf', 'parse_timeout', "
    "'ocr_failed', 'empty_document', 'corrupt_document', 'injection_flagged', 'embedding_quota', 'internal', "
    "'insufficient_content', 'budget_exhausted', 'provider_failed', 'content_changed'"
)


def _job_checks(kinds: str, states: str, codes: str) -> str:
    return f"""
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_kind;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_kind CHECK (kind IN ({kinds}));
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_state;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_state CHECK (state IN ({states}));
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_error_code;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_error_code CHECK (error_code IS NULL OR error_code IN ({codes}));
"""


UPGRADE = (
    _job_checks(f"{_KINDS}, 'crawl'", f"{_STATES}, 'crawling'", f"{_CODES}, 'domain_unverified', 'site_unreachable'")
    + _TRANSITION % "WHEN 'crawl' THEN ARRAY['queued', 'crawling', 'done']"
    + r"""
CREATE TABLE IF NOT EXISTS crawl_targets (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    domain_id uuid NOT NULL,
    source_id uuid NOT NULL,
    name varchar(200) NOT NULL,
    start_urls text[] NOT NULL,
    include_patterns text[] NOT NULL DEFAULT '{}',
    exclude_patterns text[] NOT NULL DEFAULT '{}',
    is_announcement boolean NOT NULL DEFAULT false,
    max_pages integer NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    next_run_at timestamptz,
    last_run_at timestamptz,
    last_job_id uuid,
    last_summary jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_crawl_targets PRIMARY KEY (id),
    CONSTRAINT uq_crawl_targets_public_id UNIQUE (public_id),
    CONSTRAINT uq_crawl_targets_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT uq_crawl_targets_source_id UNIQUE (source_id),
    CONSTRAINT fk_crawl_targets_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_crawl_targets_bot FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_crawl_targets_domain FOREIGN KEY (domain_id, institution_id)
        REFERENCES domains (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_crawl_targets_source FOREIGN KEY (source_id, institution_id)
        REFERENCES sources (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT ck_crawl_targets_public_id CHECK (public_id ~ '^crw_[0-9A-Za-z]{22}$'),
    CONSTRAINT ck_crawl_targets_start_urls CHECK (cardinality(start_urls) BETWEEN 1 AND 10),
    CONSTRAINT ck_crawl_targets_patterns CHECK (
        cardinality(include_patterns) <= 50 AND cardinality(exclude_patterns) <= 50),
    CONSTRAINT ck_crawl_targets_max_pages CHECK (max_pages BETWEEN 1 AND 500)
);
CREATE INDEX IF NOT EXISTS ix_crawl_targets_bot_id ON crawl_targets (bot_id);
CREATE INDEX IF NOT EXISTS ix_crawl_targets_domain_id ON crawl_targets (domain_id);
CREATE INDEX IF NOT EXISTS ix_crawl_targets_next_run_at ON crawl_targets (next_run_at) WHERE enabled;

CREATE TABLE IF NOT EXISTS crawl_pages (
    id uuid NOT NULL,
    institution_id uuid NOT NULL,
    target_id uuid NOT NULL,
    url varchar(2000) NOT NULL,
    etag varchar(500),
    last_modified varchar(100),
    content_hash varchar(64),
    last_status integer,
    consecutive_failures integer NOT NULL DEFAULT 0,
    last_crawled_at timestamptz,
    document_id uuid,
    CONSTRAINT pk_crawl_pages PRIMARY KEY (id),
    CONSTRAINT uq_crawl_pages_target_id_url UNIQUE (target_id, url),
    CONSTRAINT fk_crawl_pages_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_crawl_pages_target FOREIGN KEY (target_id, institution_id)
        REFERENCES crawl_targets (id, institution_id) ON DELETE CASCADE,
    -- A document an editor deleted leaves its page known without one: it is not brought back.
    CONSTRAINT fk_crawl_pages_document FOREIGN KEY (document_id, institution_id)
        REFERENCES documents (id, institution_id) ON DELETE SET NULL (document_id),
    CONSTRAINT ck_crawl_pages_failures CHECK (consecutive_failures >= 0)
);
CREATE INDEX IF NOT EXISTS ix_crawl_pages_document_id ON crawl_pages (document_id);

ALTER TABLE crawl_targets ENABLE ROW LEVEL SECURITY;
ALTER TABLE crawl_targets FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS crawl_targets_tenant ON crawl_targets;
CREATE POLICY crawl_targets_tenant ON crawl_targets FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS crawl_targets_maint ON crawl_targets;
CREATE POLICY crawl_targets_maint ON crawl_targets FOR ALL TO justbot_maint USING (true) WITH CHECK (true);
ALTER TABLE crawl_pages ENABLE ROW LEVEL SECURITY;
ALTER TABLE crawl_pages FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS crawl_pages_tenant ON crawl_pages;
CREATE POLICY crawl_pages_tenant ON crawl_pages FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS crawl_pages_maint ON crawl_pages;
CREATE POLICY crawl_pages_maint ON crawl_pages FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

REVOKE ALL ON crawl_targets, crawl_pages FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON crawl_targets, crawl_pages TO justbot_app;
-- Where a target reads is fixed: wider reach is a new target, approved on its own (ING-093).
GRANT UPDATE (name, exclude_patterns, enabled, next_run_at, last_run_at, last_job_id, last_summary)
    ON crawl_targets TO justbot_app;
GRANT UPDATE (etag, last_modified, content_hash, last_status, consecutive_failures, last_crawled_at, document_id)
    ON crawl_pages TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON crawl_targets, crawl_pages TO justbot_maint;

DROP POLICY IF EXISTS crawl_targets_owner_due ON crawl_targets;
CREATE POLICY crawl_targets_owner_due ON crawl_targets FOR SELECT TO justbot_owner USING (enabled);
DROP POLICY IF EXISTS domains_owner_crawl ON domains;
CREATE POLICY domains_owner_crawl ON domains FOR SELECT TO justbot_owner USING (verified_at IS NOT NULL);
CREATE OR REPLACE FUNCTION crawl_due(p_now timestamptz, p_limit integer)
RETURNS TABLE (institution_id uuid, target_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT t.institution_id, t.id
      FROM public.crawl_targets t
      JOIN public.domains d ON d.id = t.domain_id
      JOIN public.institutions i ON i.id = t.institution_id
     WHERE t.enabled AND t.next_run_at <= p_now AND d.verified_at IS NOT NULL AND i.status = 'active'
     ORDER BY t.next_run_at
     LIMIT least(greatest(p_limit, 0), 200)
$$;
REVOKE ALL ON FUNCTION crawl_due(timestamptz, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION crawl_due(timestamptz, integer) TO justbot_app;

CREATE INDEX IF NOT EXISTS ix_chunks_expires_at ON chunks (expires_at)
    WHERE is_active AND NOT pinned AND expires_at IS NOT NULL;
DROP POLICY IF EXISTS chunks_owner_expired ON chunks;
CREATE POLICY chunks_owner_expired ON chunks FOR SELECT TO justbot_owner
    USING (is_active AND NOT pinned AND expires_at IS NOT NULL);
CREATE OR REPLACE FUNCTION expired_announcements(p_now timestamptz, p_limit integer)
RETURNS TABLE (institution_id uuid, bot_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT DISTINCT c.institution_id, c.bot_id
      FROM public.chunks c
     WHERE c.is_active AND NOT c.pinned AND c.expires_at IS NOT NULL AND c.expires_at <= p_now
       AND c.bot_id IS NOT NULL
     LIMIT least(greatest(p_limit, 0), 1000)
$$;
REVOKE ALL ON FUNCTION expired_announcements(timestamptz, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION expired_announcements(timestamptz, integer) TO justbot_app;
"""
)

DOWNGRADE = (
    r"""
DROP FUNCTION IF EXISTS expired_announcements(timestamptz, integer);
DROP POLICY IF EXISTS chunks_owner_expired ON chunks;
DROP INDEX IF EXISTS ix_chunks_expires_at;
DROP FUNCTION IF EXISTS crawl_due(timestamptz, integer);
DROP POLICY IF EXISTS domains_owner_crawl ON domains;
DROP TABLE IF EXISTS crawl_pages;
DROP TABLE IF EXISTS crawl_targets;
-- FORCE binds the owner too: lifted for this statement only, inside the migration's transaction.
ALTER TABLE jobs NO FORCE ROW LEVEL SECURITY;
DELETE FROM jobs WHERE kind = 'crawl';
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;
"""
    + _TRANSITION % ""
    + _job_checks(_KINDS, _STATES, _CODES)
)


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
