"""Shared legislation collections (#155, ING-110 to ING-112, ARC-024).

- `collections`: the platform's catalogue (KVKK, the YOK framework...). Each has one source of the
  platform tenant holding its documents; only the maintenance role writes either.
- `bot_collections`: which collections a bot reads (a tenant table).
- `chunks.collection_id`: set on the platform's chunks of a collection, so a tenant's read policy
  can name them without a join.
- Read policies for the app role: a tenant sees the platform rows of the collections one of its
  bots turned on, nothing else, and writes none of them (the tenant policies' WITH CHECK still
  demands its own institution).
- `collection_changed`: a new version of a collection raises the content version of every bot
  that reads it, in whichever institution (ING-112). Ids in, a count out; only in a session of the
  platform tenant (the worker indexing the collection).
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "029"
down_revision = "028"
branch_labels = None
depends_on = None

PLATFORM = "00000000-0000-7000-8000-000000000001"

UPGRADE = rf"""
CREATE TABLE IF NOT EXISTS collections (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    key varchar(64) NOT NULL,
    name varchar(200) NOT NULL,
    description varchar(1000) NOT NULL DEFAULT '',
    official_url varchar(2000) NOT NULL,
    effective_date date,
    source_id uuid NOT NULL,
    status varchar(16) NOT NULL DEFAULT 'active',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_collections PRIMARY KEY (id),
    CONSTRAINT uq_collections_public_id UNIQUE (public_id),
    CONSTRAINT uq_collections_key UNIQUE (key),
    CONSTRAINT uq_collections_source_id UNIQUE (source_id),
    CONSTRAINT fk_collections_source_id_sources FOREIGN KEY (source_id) REFERENCES sources (id) ON DELETE CASCADE,
    CONSTRAINT ck_collections_public_id CHECK (public_id ~ '^col_[0-9A-Za-z]{{22}}$'),
    CONSTRAINT ck_collections_key CHECK (key ~ '^[a-z0-9][a-z0-9-]{{1,63}}$'),
    CONSTRAINT ck_collections_official_url CHECK (official_url ~ '^https://'),
    CONSTRAINT ck_collections_status CHECK (status IN ('active', 'retired'))
);
REVOKE ALL ON collections FROM PUBLIC;
GRANT SELECT ON collections TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON collections TO justbot_maint;

CREATE TABLE IF NOT EXISTS bot_collections (
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    collection_id uuid NOT NULL,
    enabled_at timestamptz NOT NULL DEFAULT now(),
    enabled_by uuid,
    CONSTRAINT pk_bot_collections PRIMARY KEY (bot_id, collection_id),
    CONSTRAINT fk_bot_collections_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_bot_collections_bot FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_bot_collections_collection_id_collections FOREIGN KEY (collection_id)
        REFERENCES collections (id) ON DELETE CASCADE,
    CONSTRAINT fk_bot_collections_enabled_by_users FOREIGN KEY (enabled_by) REFERENCES users (id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS ix_bot_collections_collection_id ON bot_collections (collection_id);
CREATE INDEX IF NOT EXISTS ix_bot_collections_institution_id ON bot_collections (institution_id);
ALTER TABLE bot_collections ENABLE ROW LEVEL SECURITY;
ALTER TABLE bot_collections FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS bot_collections_tenant ON bot_collections;
CREATE POLICY bot_collections_tenant ON bot_collections FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS bot_collections_maint ON bot_collections;
CREATE POLICY bot_collections_maint ON bot_collections FOR ALL TO justbot_maint USING (true) WITH CHECK (true);
REVOKE ALL ON bot_collections FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON bot_collections TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON bot_collections TO justbot_maint;

ALTER TABLE chunks ADD COLUMN IF NOT EXISTS collection_id uuid;
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS fk_chunks_collection_id_collections;
ALTER TABLE chunks ADD CONSTRAINT fk_chunks_collection_id_collections FOREIGN KEY (collection_id)
    REFERENCES collections (id) ON DELETE CASCADE;
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS ck_chunks_collection;
ALTER TABLE chunks ADD CONSTRAINT ck_chunks_collection CHECK (
    collection_id IS NULL OR (institution_id = '{PLATFORM}'::uuid AND bot_id IS NULL));
CREATE INDEX IF NOT EXISTS ix_chunks_collection_id_active ON chunks (collection_id) WHERE is_active;

-- What a tenant may read of the platform: rows of collections one of its bots turned on. Only
-- the app role, only SELECT; writes still pass the tenant policies alone.
CREATE OR REPLACE FUNCTION app_enabled_collections() RETURNS uuid[]
LANGUAGE sql STABLE PARALLEL SAFE
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT coalesce(array_agg(DISTINCT bc.collection_id), '{{}}')
      FROM public.bot_collections bc
     WHERE bc.institution_id = app_current_institution()
$$;
REVOKE ALL ON FUNCTION app_enabled_collections() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_enabled_collections() TO justbot_app;

DROP POLICY IF EXISTS chunks_shared ON chunks;
CREATE POLICY chunks_shared ON chunks FOR SELECT TO justbot_app
    USING (collection_id = ANY ((SELECT app_enabled_collections())::uuid[]) AND (SELECT app_content_readable()));
DROP POLICY IF EXISTS sources_shared ON sources;
CREATE POLICY sources_shared ON sources FOR SELECT TO justbot_app
    USING (institution_id = '{PLATFORM}'::uuid AND id IN (
        SELECT c.source_id FROM collections c WHERE c.id = ANY ((SELECT app_enabled_collections())::uuid[])));
DROP POLICY IF EXISTS documents_shared ON documents;
CREATE POLICY documents_shared ON documents FOR SELECT TO justbot_app
    USING (institution_id = '{PLATFORM}'::uuid AND source_id IN (
        SELECT c.source_id FROM collections c WHERE c.id = ANY ((SELECT app_enabled_collections())::uuid[])));
DROP POLICY IF EXISTS document_versions_shared ON document_versions;
CREATE POLICY document_versions_shared ON document_versions FOR SELECT TO justbot_app
    USING (institution_id = '{PLATFORM}'::uuid AND (SELECT app_content_readable()) AND document_id IN (
        SELECT d.id FROM documents d JOIN collections c ON c.source_id = d.source_id
         WHERE c.id = ANY ((SELECT app_enabled_collections())::uuid[])));

-- A new version of a collection: every bot reading it has new content (ING-112).
DROP POLICY IF EXISTS bot_collections_owner_changed ON bot_collections;
CREATE POLICY bot_collections_owner_changed ON bot_collections FOR SELECT TO justbot_owner USING (true);
DROP POLICY IF EXISTS bots_owner_collection_read ON bots;
CREATE POLICY bots_owner_collection_read ON bots FOR SELECT TO justbot_owner
    USING (id IN (SELECT bc.bot_id FROM bot_collections bc));
DROP POLICY IF EXISTS bots_owner_collection_changed ON bots;
CREATE POLICY bots_owner_collection_changed ON bots FOR UPDATE TO justbot_owner
    USING (id IN (SELECT bc.bot_id FROM bot_collections bc)) WITH CHECK (true);
CREATE OR REPLACE FUNCTION collection_changed(p_collection uuid)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    changed integer;
BEGIN
    -- Only the platform tenant's own work (its ingest worker) may touch other tenants' bots.
    IF app_current_institution() IS DISTINCT FROM '{PLATFORM}'::uuid THEN
        RAISE EXCEPTION 'collection_changed: platform tenant only' USING ERRCODE = '42501';
    END IF;
    UPDATE public.bots b SET content_version = b.content_version + 1
     WHERE b.id IN (SELECT bc.bot_id FROM public.bot_collections bc WHERE bc.collection_id = p_collection);
    GET DIAGNOSTICS changed = ROW_COUNT;
    RETURN changed;
END
$$;
REVOKE ALL ON FUNCTION collection_changed(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION collection_changed(uuid) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS collection_changed(uuid);
DROP POLICY IF EXISTS bots_owner_collection_changed ON bots;
DROP POLICY IF EXISTS bots_owner_collection_read ON bots;
DROP POLICY IF EXISTS document_versions_shared ON document_versions;
DROP POLICY IF EXISTS documents_shared ON documents;
DROP POLICY IF EXISTS sources_shared ON sources;
DROP POLICY IF EXISTS chunks_shared ON chunks;
DROP FUNCTION IF EXISTS app_enabled_collections();
DROP INDEX IF EXISTS ix_chunks_collection_id_active;
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS ck_chunks_collection;
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS fk_chunks_collection_id_collections;
ALTER TABLE chunks DROP COLUMN IF EXISTS collection_id;
DROP TABLE IF EXISTS bot_collections;
DROP TABLE IF EXISTS collections;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
