"""Institution API keys (`sk_`, #149, SEC-090, SEC-091; decision record 2026-12-20-kurum-api).

A key is stored as an HMAC under the server pepper, with a short prefix to show. After a
rotation the replaced hash stays valid until `previous_valid_until` (at most 24 hours). Rows are
never deleted: a revoked key keeps saying who held what. `bot_ids` empty means every bot of the
institution; ids of deleted bots stay in it, so a key narrowed to a bot never widens when that
bot is deleted.

A caller holds only the key, not the institution, so one SECURITY DEFINER lookup answers it with
ids alone; the caller opens a tenant session with them and checks the rest there.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "025"
down_revision = "024"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS api_keys (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    name varchar(120) NOT NULL,
    key_prefix varchar(16) NOT NULL,
    key_hash bytea NOT NULL,
    previous_key_hash bytea,
    previous_valid_until timestamptz,
    scopes text[] NOT NULL,
    bot_ids uuid[] NOT NULL DEFAULT '{}',
    ip_allowlist cidr[] NOT NULL DEFAULT '{}',
    rate_limit_per_min integer,
    expires_at timestamptz NOT NULL,
    last_used_at timestamptz,
    revoked_at timestamptz,
    created_by varchar(40) NOT NULL,
    rotated_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_api_keys PRIMARY KEY (id),
    CONSTRAINT uq_api_keys_public_id UNIQUE (public_id),
    CONSTRAINT uq_api_keys_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT uq_api_keys_key_hash UNIQUE (key_hash),
    CONSTRAINT uq_api_keys_previous_key_hash UNIQUE (previous_key_hash),
    CONSTRAINT fk_api_keys_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT ck_api_keys_public_id CHECK (public_id ~ '^key_[0-9A-Za-z]{22}$'),
    CONSTRAINT ck_api_keys_key_hash CHECK (octet_length(key_hash) = 32),
    CONSTRAINT ck_api_keys_previous CHECK ((previous_key_hash IS NULL) = (previous_valid_until IS NULL)
        AND (previous_key_hash IS NULL OR octet_length(previous_key_hash) = 32)),
    CONSTRAINT ck_api_keys_scopes CHECK (cardinality(scopes) > 0 AND scopes <@ ARRAY['chat', 'sources:write']),
    CONSTRAINT ck_api_keys_bots CHECK (cardinality(bot_ids) <= 50),
    CONSTRAINT ck_api_keys_ips CHECK (cardinality(ip_allowlist) <= 20),
    CONSTRAINT ck_api_keys_rate CHECK (rate_limit_per_min IS NULL OR rate_limit_per_min > 0)
);
CREATE INDEX IF NOT EXISTS ix_api_keys_institution_id_created_at ON api_keys (institution_id, created_at);

ALTER TABLE api_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE api_keys FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS api_keys_tenant ON api_keys;
CREATE POLICY api_keys_tenant ON api_keys FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS api_keys_maint ON api_keys;
CREATE POLICY api_keys_maint ON api_keys FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

REVOKE ALL ON api_keys FROM PUBLIC;
GRANT SELECT, INSERT ON api_keys TO justbot_app;
-- What a key may do is fixed when it is made: the app role cannot widen one later.
GRANT UPDATE (key_prefix, key_hash, previous_key_hash, previous_valid_until, expires_at, last_used_at,
              revoked_at, rotated_at) ON api_keys TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON api_keys TO justbot_maint;

DROP POLICY IF EXISTS api_keys_owner_lookup ON api_keys;
CREATE POLICY api_keys_owner_lookup ON api_keys FOR SELECT TO justbot_owner USING (revoked_at IS NULL);
CREATE OR REPLACE FUNCTION api_key_lookup(p_key_hash bytea)
RETURNS TABLE (key_id uuid, institution_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT k.id, k.institution_id
      FROM public.api_keys k
      JOIN public.institutions i ON i.id = k.institution_id
     WHERE (k.key_hash = p_key_hash OR k.previous_key_hash = p_key_hash)
       AND k.revoked_at IS NULL AND i.status = 'active'
$$;
REVOKE ALL ON FUNCTION api_key_lookup(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION api_key_lookup(bytea) TO justbot_app;

-- A page pushed again may have moved (ING-100).
GRANT UPDATE (external_url) ON documents TO justbot_app;
"""

DOWNGRADE = r"""
REVOKE UPDATE (external_url) ON documents FROM justbot_app;
DROP FUNCTION IF EXISTS api_key_lookup(bytea);
DROP TABLE IF EXISTS api_keys;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
