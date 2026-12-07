"""Baseline: extensions, tenant helper, institutions, append-only audit log, RLS.

Revision ID: 001
Revises:
Covers: ARC-020, ARC-021, ARC-022, ARC-030, CON-023
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "001"
down_revision = None
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;
CREATE EXTENSION IF NOT EXISTS citext;

-- NULL when no tenant is set (or after SET LOCAL ended): every tenant policy then matches nothing.
CREATE OR REPLACE FUNCTION app_current_institution() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE
SET search_path = pg_catalog, public, pg_temp
AS $$ SELECT nullif(current_setting('app.institution_id', true), '')::uuid $$;

CREATE TABLE IF NOT EXISTS institutions (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    name text NOT NULL,
    slug varchar(63) NOT NULL,
    status varchar(16) NOT NULL DEFAULT 'pending',
    allowed_email_domains text[] NOT NULL DEFAULT '{}'::text[],
    plan varchar(32) NOT NULL DEFAULT 'pilot',
    monthly_token_budget bigint NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_institutions PRIMARY KEY (id),
    CONSTRAINT uq_institutions_public_id UNIQUE (public_id),
    CONSTRAINT uq_institutions_slug UNIQUE (slug),
    CONSTRAINT ck_institutions_status CHECK (status IN ('pending', 'active', 'suspended')),
    CONSTRAINT ck_institutions_slug_shape CHECK (slug ~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$'),
    CONSTRAINT ck_institutions_budget_non_negative CHECK (monthly_token_budget >= 0)
);

ALTER TABLE institutions ENABLE ROW LEVEL SECURITY;
ALTER TABLE institutions FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS institutions_tenant ON institutions;
CREATE POLICY institutions_tenant ON institutions FOR ALL TO justbot_app, justbot_owner
    USING (id = app_current_institution())
    WITH CHECK (id = app_current_institution());
DROP POLICY IF EXISTS institutions_maint ON institutions;
CREATE POLICY institutions_maint ON institutions FOR ALL TO justbot_maint
    USING (true) WITH CHECK (true);
REVOKE ALL ON institutions FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON institutions TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON institutions TO justbot_maint;

CREATE TABLE IF NOT EXISTS audit_log (
    id uuid NOT NULL,
    institution_id uuid NOT NULL,
    chain_index bigint NOT NULL DEFAULT 0,
    actor_type varchar(16) NOT NULL,
    actor_id varchar(64),
    action varchar(64) NOT NULL,
    target varchar(128),
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    ip_hash varchar(64),
    created_at timestamptz NOT NULL DEFAULT now(),
    prev_hash bytea NOT NULL DEFAULT '\x'::bytea,
    row_hash bytea NOT NULL DEFAULT '\x'::bytea,
    CONSTRAINT pk_audit_log PRIMARY KEY (id),
    CONSTRAINT fk_audit_log_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE RESTRICT,
    CONSTRAINT uq_audit_log_institution_id_chain_index UNIQUE (institution_id, chain_index),
    CONSTRAINT ck_audit_log_actor_type CHECK (actor_type IN ('user', 'staff', 'system', 'api_key'))
);

-- Canonical row digest; the trigger and the verifier both use this one definition.
CREATE OR REPLACE FUNCTION audit_row_hash(
    p_prev bytea, p_id uuid, p_institution uuid, p_index bigint, p_actor_type text, p_actor_id text,
    p_action text, p_target text, p_metadata jsonb, p_ip_hash text, p_created_at timestamptz
) RETURNS bytea
LANGUAGE sql IMMUTABLE PARALLEL SAFE
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT sha256(convert_to(jsonb_build_array(
        encode(p_prev, 'hex'), p_id::text, p_institution::text, p_index, p_actor_type, p_actor_id,
        p_action, p_target, p_metadata,
        p_ip_hash, to_char(p_created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US')
    )::text, 'UTF8'))
$$;

-- Links each new row to the previous row of the same institution. Serialized per
-- institution with an advisory lock; caller-supplied chain fields are ignored.
CREATE OR REPLACE FUNCTION audit_log_chain() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    last_hash bytea;
    last_index bigint;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('audit_log:' || NEW.institution_id::text, 0));
    SELECT row_hash, chain_index INTO last_hash, last_index
      FROM public.audit_log WHERE institution_id = NEW.institution_id
      ORDER BY chain_index DESC LIMIT 1;
    NEW.prev_hash := coalesce(last_hash, '\x0000000000000000000000000000000000000000000000000000000000000000'::bytea);
    NEW.chain_index := coalesce(last_index, 0) + 1;
    NEW.created_at := now();
    NEW.row_hash := public.audit_row_hash(NEW.prev_hash, NEW.id, NEW.institution_id, NEW.chain_index, NEW.actor_type,
        NEW.actor_id, NEW.action, NEW.target, NEW.metadata, NEW.ip_hash, NEW.created_at);
    RETURN NEW;
END
$$;

DROP TRIGGER IF EXISTS audit_log_chain ON audit_log;
CREATE TRIGGER audit_log_chain BEFORE INSERT ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_chain();

ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS audit_log_tenant_read ON audit_log;
CREATE POLICY audit_log_tenant_read ON audit_log FOR SELECT TO justbot_app, justbot_owner
    USING (institution_id = app_current_institution());
DROP POLICY IF EXISTS audit_log_tenant_append ON audit_log;
CREATE POLICY audit_log_tenant_append ON audit_log FOR INSERT TO justbot_app, justbot_owner
    WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS audit_log_maint_read ON audit_log;
CREATE POLICY audit_log_maint_read ON audit_log FOR SELECT TO justbot_maint USING (true);
DROP POLICY IF EXISTS audit_log_maint_append ON audit_log;
CREATE POLICY audit_log_maint_append ON audit_log FOR INSERT TO justbot_maint WITH CHECK (true);
REVOKE ALL ON audit_log FROM PUBLIC;
-- Append-only: no UPDATE, DELETE or TRUNCATE for any runtime role (ARC-030).
GRANT SELECT, INSERT ON audit_log TO justbot_app, justbot_maint;

REVOKE ALL ON FUNCTION app_current_institution() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_current_institution() TO justbot_app, justbot_maint;
REVOKE ALL ON FUNCTION audit_row_hash(bytea, uuid, uuid, bigint, text, text, text, text, jsonb, text, timestamptz) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION audit_row_hash(bytea, uuid, uuid, bigint, text, text, text, text, jsonb, text, timestamptz)
    TO justbot_app, justbot_maint;
REVOKE ALL ON FUNCTION audit_log_chain() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION audit_log_chain() TO justbot_app, justbot_maint;
"""

DOWNGRADE = r"""
DROP TABLE IF EXISTS audit_log;
DROP FUNCTION IF EXISTS audit_log_chain();
DROP FUNCTION IF EXISTS audit_row_hash(bytea, uuid, uuid, bigint, text, text, text, text, jsonb, text, timestamptz);
DROP TABLE IF EXISTS institutions;
DROP FUNCTION IF EXISTS app_current_institution();
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
