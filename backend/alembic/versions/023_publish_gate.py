"""The publish gate (#131, Spec 06 section 7; decision record 2026-12-19-yayin-kapisi).

- `jobs` gets the `gate` kind, walking `queued -> evaluating -> done`, and its failure codes
  (`insufficient_content`, `budget_exhausted`, `provider_failed`, `content_changed`); the transition trigger of
  migration 009 learns the path.
- `gate_runs` holds one run per job: the bot, the content version it measured, the gate version,
  the token estimate shown before it and what it spent, the outcome, the three sections and the
  items. Forced RLS; the app role reads, inserts and updates (the worker writes the result).
- `bot_status_changes` links a publish to the run that allowed it (`gate_run_id`) and marks an
  owner's override (`override`). A publish through a passed gate needs no reason; every other
  change still carries one of 10 to 500 characters.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "023"
down_revision = "022"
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

_CODES = (
    "'unsupported_type', 'too_large', 'too_many_pages', 'archive_bomb', 'encrypted_pdf', 'parse_timeout', "
    "'ocr_failed', 'empty_document', 'corrupt_document', 'injection_flagged', 'embedding_quota', 'internal'"
)
_STATES = "'queued', 'sniffing', 'parsing', 'chunking', 'scanning', 'embedding', 'indexing', 'done', 'failed'"

UPGRADE = (
    f"""
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_kind;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_kind CHECK (kind IN ('ingest', 'reembed', 'delete', 'gate'));
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_state;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_state CHECK (state IN ({_STATES}, 'evaluating'));
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_error_code;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_error_code CHECK (error_code IS NULL OR error_code IN (
    {_CODES}, 'insufficient_content', 'budget_exhausted', 'provider_failed', 'content_changed'));
"""
    + _TRANSITION % "WHEN 'gate' THEN ARRAY['queued', 'evaluating', 'done']"
    + r"""
CREATE TABLE IF NOT EXISTS gate_runs (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    job_id uuid NOT NULL,
    content_version integer NOT NULL,
    gate_version integer NOT NULL,
    estimate_tokens bigint NOT NULL,
    tokens_in bigint NOT NULL DEFAULT 0,
    tokens_out bigint NOT NULL DEFAULT 0,
    outcome varchar(16),
    sections jsonb NOT NULL DEFAULT '[]'::jsonb,
    items jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_by varchar(40) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz, -- the worker began it: a reclaimed run fails instead of paying again
    settings_hash varchar(64) NOT NULL DEFAULT '', -- the answer settings it measured
    content_hash varchar(64) NOT NULL DEFAULT '', -- the passages it measured (a security failure's key)
    finished_at timestamptz,
    CONSTRAINT pk_gate_runs PRIMARY KEY (id),
    CONSTRAINT uq_gate_runs_public_id UNIQUE (public_id),
    CONSTRAINT uq_gate_runs_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT fk_gate_runs_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_gate_runs_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    -- NO ACTION, not CASCADE: removing a job must not take the run, and with it the publish
    -- history that points at it (deleting the bot still removes all three in one statement).
    CONSTRAINT fk_gate_runs_job_id_jobs FOREIGN KEY (job_id) REFERENCES jobs (id),
    CONSTRAINT ck_gate_runs_outcome CHECK (outcome IS NULL OR outcome IN ('passed', 'failed', 'overridable')),
    CONSTRAINT ck_gate_runs_tokens CHECK (estimate_tokens >= 0 AND tokens_in >= 0 AND tokens_out >= 0),
    CONSTRAINT ck_gate_runs_finished CHECK ((outcome IS NULL) OR (finished_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS ix_gate_runs_bot_id_created_at ON gate_runs (bot_id, created_at);
CREATE INDEX IF NOT EXISTS ix_gate_runs_job_id ON gate_runs (job_id);

ALTER TABLE gate_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE gate_runs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS gate_runs_tenant ON gate_runs;
CREATE POLICY gate_runs_tenant ON gate_runs FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS gate_runs_maint ON gate_runs;
CREATE POLICY gate_runs_maint ON gate_runs FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

REVOKE ALL ON gate_runs FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON gate_runs TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON gate_runs TO justbot_maint;

ALTER TABLE bot_status_changes ADD COLUMN IF NOT EXISTS gate_run_id uuid;
ALTER TABLE bot_status_changes ADD COLUMN IF NOT EXISTS override boolean NOT NULL DEFAULT false;
ALTER TABLE bot_status_changes DROP CONSTRAINT IF EXISTS fk_bot_status_changes_gate_run;
ALTER TABLE bot_status_changes ADD CONSTRAINT fk_bot_status_changes_gate_run FOREIGN KEY (gate_run_id, institution_id)
    REFERENCES gate_runs (id, institution_id); -- NO ACTION: a publish record outlives nothing it points at
ALTER TABLE bot_status_changes ALTER COLUMN reason DROP NOT NULL;
ALTER TABLE bot_status_changes DROP CONSTRAINT IF EXISTS ck_bot_status_changes_reason;
ALTER TABLE bot_status_changes ADD CONSTRAINT ck_bot_status_changes_reason CHECK (
    -- A NULL reason makes char_length NULL, and a NULL check passes: the first branch says NOT NULL.
    (reason IS NOT NULL AND char_length(reason) BETWEEN 10 AND 500)
    OR (reason IS NULL AND status = 'published' AND gate_run_id IS NOT NULL AND NOT override)
);
ALTER TABLE bot_status_changes DROP CONSTRAINT IF EXISTS ck_bot_status_changes_override;
ALTER TABLE bot_status_changes ADD CONSTRAINT ck_bot_status_changes_override CHECK (NOT override OR gate_run_id IS NOT NULL);
"""
)

DOWNGRADE = (
    r"""
ALTER TABLE bot_status_changes DROP CONSTRAINT IF EXISTS ck_bot_status_changes_override;
ALTER TABLE bot_status_changes DROP CONSTRAINT IF EXISTS ck_bot_status_changes_reason;
-- Both tables FORCE row level security, which binds the owner too: lifted for these two
-- statements only, inside the migration's transaction (as 010 does).
ALTER TABLE bot_status_changes NO FORCE ROW LEVEL SECURITY;
UPDATE bot_status_changes SET reason = 'Yayın kapısından geçti.' WHERE reason IS NULL;
ALTER TABLE bot_status_changes FORCE ROW LEVEL SECURITY;
ALTER TABLE bot_status_changes ALTER COLUMN reason SET NOT NULL;
ALTER TABLE bot_status_changes ADD CONSTRAINT ck_bot_status_changes_reason CHECK (char_length(reason) BETWEEN 10 AND 500);
ALTER TABLE bot_status_changes DROP CONSTRAINT IF EXISTS fk_bot_status_changes_gate_run;
ALTER TABLE bot_status_changes DROP COLUMN IF EXISTS override;
ALTER TABLE bot_status_changes DROP COLUMN IF EXISTS gate_run_id;
DROP TABLE IF EXISTS gate_runs;
ALTER TABLE jobs NO FORCE ROW LEVEL SECURITY;
DELETE FROM jobs WHERE kind = 'gate';
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;
"""
    + _TRANSITION % ""
    + f"""
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_error_code;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_error_code CHECK (error_code IS NULL OR error_code IN ({_CODES}));
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_state;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_state CHECK (state IN ({_STATES}));
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_kind;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_kind CHECK (kind IN ('ingest', 'reembed', 'delete'));
"""
)


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
