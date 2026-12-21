"""Platform switches (OPS-073, #160): the platform-wide search-only mode.

- `platform_switches`: one row per switch (only `search_only` for now), seeded off. No tenant
  data: every app session may read it (the chat reads it in a tenant session); only `admin`
  platform staff may change it, in a user session with no tenant set (the staff policies of
  migration 005), never the platform tenant or any institution.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "030"
down_revision = "029"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS platform_switches (
    name varchar(32) NOT NULL,
    enabled boolean NOT NULL DEFAULT false,
    reason varchar(500) NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by uuid,
    CONSTRAINT pk_platform_switches PRIMARY KEY (name),
    CONSTRAINT ck_platform_switches_name CHECK (name IN ('search_only')),
    CONSTRAINT fk_platform_switches_updated_by_users FOREIGN KEY (updated_by) REFERENCES users (id) ON DELETE SET NULL
);
INSERT INTO platform_switches (name) VALUES ('search_only') ON CONFLICT (name) DO NOTHING;
ALTER TABLE platform_switches ENABLE ROW LEVEL SECURITY;
ALTER TABLE platform_switches FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS platform_switches_read ON platform_switches;
CREATE POLICY platform_switches_read ON platform_switches FOR SELECT TO justbot_app USING (true);
DROP POLICY IF EXISTS platform_switches_staff_update ON platform_switches;
CREATE POLICY platform_switches_staff_update ON platform_switches FOR UPDATE TO justbot_app
    USING (app_current_institution() IS NULL AND app_is_platform_staff('admin'))
    WITH CHECK (app_current_institution() IS NULL AND app_is_platform_staff('admin'));
REVOKE ALL ON platform_switches FROM PUBLIC;
GRANT SELECT ON platform_switches TO justbot_app;
GRANT UPDATE (enabled, reason, updated_at, updated_by) ON platform_switches TO justbot_app;
"""

DOWNGRADE = r"""
DROP TABLE IF EXISTS platform_switches;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
