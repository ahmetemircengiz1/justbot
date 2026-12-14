"""Widgets: the chat gate of an institution (Spec 01 §5, SEC-064, SEC-090, SEC-092, API-051).

A widget names the sites it may be embedded in (`allowed_origins`, exact
origins), its theme, its question allowance and the bots it offers
(`widget_bots`, composite keys so a widget can only offer its own
institution's bots). Its publishable key (`pk_`) is stored as an HMAC under
the server pepper; only a short prefix is kept to show.

Public callers hold only the widget's public id or its key, never the
institution, so two SECURITY DEFINER lookups answer them: each returns the
widget's ids only when the widget and its institution are active, and the
caller opens a tenant session with that institution for the rest.

`conversations.widget_id` gets its foreign key: deleting a widget keeps its
conversations (they are the institution's records) and clears the link.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "017"
down_revision = "016"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS widgets (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    name varchar(120) NOT NULL,
    allowed_origins text[] NOT NULL DEFAULT '{}',
    theme jsonb NOT NULL DEFAULT '{}'::jsonb,
    usage_limit jsonb NOT NULL DEFAULT '{}'::jsonb,
    privacy_url text NOT NULL DEFAULT '',
    auto_routing boolean NOT NULL DEFAULT false,
    direct_access boolean NOT NULL DEFAULT false,
    human_check_mode varchar(16) NOT NULL DEFAULT 'invisible',
    status varchar(16) NOT NULL DEFAULT 'active',
    key_prefix varchar(16) NOT NULL,
    key_hash bytea NOT NULL,
    key_rotated_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_widgets PRIMARY KEY (id),
    CONSTRAINT uq_widgets_public_id UNIQUE (public_id),
    CONSTRAINT uq_widgets_id_institution_id UNIQUE (id, institution_id),
    CONSTRAINT uq_widgets_key_hash UNIQUE (key_hash),
    CONSTRAINT fk_widgets_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT ck_widgets_public_id CHECK (public_id ~ '^wdg_[0-9A-Za-z]{22}$'),
    CONSTRAINT ck_widgets_status CHECK (status IN ('active', 'disabled')),
    CONSTRAINT ck_widgets_human_check_mode CHECK (human_check_mode IN ('invisible', 'always')),
    CONSTRAINT ck_widgets_key_hash CHECK (octet_length(key_hash) = 32),
    CONSTRAINT ck_widgets_origins CHECK (cardinality(allowed_origins) <= 20),
    CONSTRAINT ck_widgets_privacy_url CHECK (privacy_url = '' OR privacy_url ~ '^https://')
);
CREATE INDEX IF NOT EXISTS ix_widgets_institution_id ON widgets (institution_id);

CREATE TABLE IF NOT EXISTS widget_bots (
    widget_id uuid NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    position smallint NOT NULL,
    CONSTRAINT pk_widget_bots PRIMARY KEY (widget_id, bot_id),
    CONSTRAINT fk_widget_bots_widget_id_institution_id_widgets FOREIGN KEY (widget_id, institution_id)
        REFERENCES widgets (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_widget_bots_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT ck_widget_bots_position CHECK (position >= 0 AND position < 10)
);
CREATE INDEX IF NOT EXISTS ix_widget_bots_bot_id ON widget_bots (bot_id);

ALTER TABLE conversations DROP CONSTRAINT IF EXISTS fk_conversations_widget_id_institution_id_widgets;
ALTER TABLE conversations ADD CONSTRAINT fk_conversations_widget_id_institution_id_widgets FOREIGN KEY (widget_id, institution_id)
    REFERENCES widgets (id, institution_id) ON DELETE SET NULL (widget_id);
CREATE INDEX IF NOT EXISTS ix_conversations_widget_id ON conversations (widget_id);

ALTER TABLE widgets ENABLE ROW LEVEL SECURITY;
ALTER TABLE widgets FORCE ROW LEVEL SECURITY;
ALTER TABLE widget_bots ENABLE ROW LEVEL SECURITY;
ALTER TABLE widget_bots FORCE ROW LEVEL SECURITY;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['widgets', 'widget_bots'] LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_tenant', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR ALL TO justbot_app USING (institution_id = app_current_institution())'
                       ' WITH CHECK (institution_id = app_current_institution())', t || '_tenant', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_maint', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR ALL TO justbot_maint USING (true) WITH CHECK (true)', t || '_maint', t);
    END LOOP;
END
$$;

REVOKE ALL ON widgets, widget_bots FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON widgets, widget_bots TO justbot_app;
GRANT UPDATE (name, allowed_origins, theme, usage_limit, privacy_url, auto_routing, direct_access,
              human_check_mode, status, key_prefix, key_hash, key_rotated_at, updated_at) ON widgets TO justbot_app;
GRANT UPDATE (position) ON widget_bots TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON widgets, widget_bots TO justbot_maint;

-- Public lookups: the caller holds a widget id (config) or a key (session), not the institution.
-- They run as the owner role, which reads only active widgets and active institutions.
DROP POLICY IF EXISTS widgets_owner_lookup ON widgets;
CREATE POLICY widgets_owner_lookup ON widgets FOR SELECT TO justbot_owner USING (status = 'active');
DROP POLICY IF EXISTS institutions_owner_active_read ON institutions;
CREATE POLICY institutions_owner_active_read ON institutions FOR SELECT TO justbot_owner USING (status = 'active');
CREATE OR REPLACE FUNCTION widget_lookup_public(p_public_id text)
RETURNS TABLE (widget_id uuid, institution_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT w.id, w.institution_id
      FROM public.widgets w
      JOIN public.institutions i ON i.id = w.institution_id
     WHERE w.public_id = p_public_id AND w.status = 'active' AND i.status = 'active'
$$;
REVOKE ALL ON FUNCTION widget_lookup_public(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION widget_lookup_public(text) TO justbot_app;

CREATE OR REPLACE FUNCTION widget_lookup_key(p_key_hash bytea)
RETURNS TABLE (widget_id uuid, institution_id uuid, public_id varchar)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT w.id, w.institution_id, w.public_id
      FROM public.widgets w
      JOIN public.institutions i ON i.id = w.institution_id
     WHERE w.key_hash = p_key_hash AND w.status = 'active' AND i.status = 'active'
$$;
REVOKE ALL ON FUNCTION widget_lookup_key(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION widget_lookup_key(bytea) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS widget_lookup_key(bytea);
DROP FUNCTION IF EXISTS widget_lookup_public(text);
DROP POLICY IF EXISTS institutions_owner_active_read ON institutions;
DROP INDEX IF EXISTS ix_conversations_widget_id;
ALTER TABLE IF EXISTS conversations DROP CONSTRAINT IF EXISTS fk_conversations_widget_id_institution_id_widgets;
DROP TABLE IF EXISTS widget_bots;
DROP TABLE IF EXISTS widgets;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
