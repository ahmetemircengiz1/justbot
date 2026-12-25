"""Domains an institution has proven to control (#152, ING-080; decision record 2026-12-20-tarayici).

The token is not a secret: the institution publishes it in DNS or on its home page. It belongs to
one institution, so another one claiming the same host has to publish its own. `verified_at` is
set while the proof stands and cleared when it lapses; `next_check_at` is when the worker looks
next (null: only when an owner asks).

A worker holds no institution before it picks a domain, so one SECURITY DEFINER function answers
with ids of due rows only.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "026"
down_revision = "025"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS domains (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    hostname varchar(253) NOT NULL,
    verification_method varchar(16) NOT NULL,
    token varchar(64) NOT NULL,
    verified_at timestamptz,
    last_checked_at timestamptz,
    next_check_at timestamptz,
    last_error varchar(16),
    failures integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_domains PRIMARY KEY (id),
    CONSTRAINT uq_domains_public_id UNIQUE (public_id),
    CONSTRAINT uq_domains_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT uq_domains_institution_id_hostname UNIQUE (institution_id, hostname),
    CONSTRAINT fk_domains_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT ck_domains_public_id CHECK (public_id ~ '^dom_[0-9A-Za-z]{22}$'),
    CONSTRAINT ck_domains_hostname CHECK (hostname ~ '^[a-z0-9.-]+$'),
    CONSTRAINT ck_domains_method CHECK (verification_method IN ('dns_txt', 'meta')),
    CONSTRAINT ck_domains_error CHECK (last_error IS NULL OR last_error IN ('not_found', 'unreachable')),
    CONSTRAINT ck_domains_failures CHECK (failures >= 0)
);
CREATE INDEX IF NOT EXISTS ix_domains_next_check_at ON domains (next_check_at) WHERE next_check_at IS NOT NULL;

ALTER TABLE domains ENABLE ROW LEVEL SECURITY;
ALTER TABLE domains FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS domains_tenant ON domains;
CREATE POLICY domains_tenant ON domains FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS domains_maint ON domains;
CREATE POLICY domains_maint ON domains FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

REVOKE ALL ON domains FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON domains TO justbot_app;
-- The host and its token never change: another host is another row with its own proof.
GRANT UPDATE (verification_method, verified_at, last_checked_at, next_check_at, last_error, failures)
    ON domains TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON domains TO justbot_maint;

DROP POLICY IF EXISTS domains_owner_due ON domains;
CREATE POLICY domains_owner_due ON domains FOR SELECT TO justbot_owner USING (next_check_at IS NOT NULL);
CREATE OR REPLACE FUNCTION domains_due(p_limit integer)
RETURNS TABLE (institution_id uuid, domain_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT d.institution_id, d.id
      FROM public.domains d
      JOIN public.institutions i ON i.id = d.institution_id
     WHERE d.next_check_at <= now() AND i.status = 'active'
     ORDER BY d.next_check_at
     LIMIT least(greatest(p_limit, 0), 200)
$$;
REVOKE ALL ON FUNCTION domains_due(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION domains_due(integer) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS domains_due(integer);
DROP TABLE IF EXISTS domains;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
