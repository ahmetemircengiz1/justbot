"""Contract end (SEC-135, #174; decision record 2026-12-24-sozlesme-sonu).

`institutions.status` gains `ended`: set by a platform admin when the contract ends
(`ended_at`); every lookup that wants `active` (keys, widgets, crawl, the panel) refuses it at
once. After the export window the worker deletes the institution's data in its own tenant
session, as the app role, and stamps `data_deleted_at`; the row itself stays as the anchor of
the audit chain (audit_log rows keep their RESTRICT key).

The app role gets DELETE on the four tenant tables it could not delete from before (API keys,
usage, support grants), and only for an ended institution: a RESTRICTIVE policy, so no other
request path can use the new grant. `ended_institutions_due` lists the institutions whose
window is over to a session with no tenant set (the worker); the owner role reads ended rows
for it alone.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "033"
down_revision = "032"
branch_labels = None
depends_on = None

NEW_DELETES = ("api_keys", "usage_daily", "usage_reports", "support_access_grants")

UPGRADE = (
    r"""
ALTER TABLE institutions ADD COLUMN IF NOT EXISTS ended_at timestamptz;
ALTER TABLE institutions ADD COLUMN IF NOT EXISTS data_deleted_at timestamptz;
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_status;
ALTER TABLE institutions ADD CONSTRAINT ck_institutions_status
    CHECK (status IN ('pending', 'active', 'suspended', 'ended'));
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_ended;
ALTER TABLE institutions ADD CONSTRAINT ck_institutions_ended
    CHECK ((status = 'ended') = (ended_at IS NOT NULL)
           AND (data_deleted_at IS NULL OR status = 'ended'));

DROP POLICY IF EXISTS institutions_owner_ended_read ON institutions;
CREATE POLICY institutions_owner_ended_read ON institutions FOR SELECT TO justbot_owner
    USING (status = 'ended');

CREATE OR REPLACE FUNCTION ended_institutions_due(p_window_days integer) RETURNS SETOF uuid
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF public.app_current_institution() IS NOT NULL THEN
        RETURN;
    END IF;
    RETURN QUERY
        SELECT i.id FROM public.institutions i
         WHERE i.status = 'ended' AND i.data_deleted_at IS NULL
           AND i.ended_at <= now() - make_interval(days => greatest(p_window_days, 1))
         ORDER BY i.ended_at;
END
$$;
REVOKE ALL ON FUNCTION ended_institutions_due(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ended_institutions_due(integer) TO justbot_app;
"""
    + "".join(
        f"""
GRANT DELETE ON {table} TO justbot_app;
DROP POLICY IF EXISTS {table}_delete_only_ended ON {table};
CREATE POLICY {table}_delete_only_ended ON {table} AS RESTRICTIVE FOR DELETE TO justbot_app
    USING (EXISTS (SELECT 1 FROM institutions i WHERE i.id = {table}.institution_id AND i.status = 'ended'));
"""
        for table in NEW_DELETES
    )
)

DOWNGRADE = (
    "".join(
        f"""
DROP POLICY IF EXISTS {table}_delete_only_ended ON {table};
REVOKE DELETE ON {table} FROM justbot_app;
"""
        for table in NEW_DELETES
    )
    + r"""
DROP FUNCTION IF EXISTS ended_institutions_due(integer);
DROP POLICY IF EXISTS institutions_owner_ended_read ON institutions;
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_ended;
-- Without `ended`, an ended institution stays closed as suspended (nothing answers either way);
-- its data, if not deleted yet, is then no longer due for the purge.
UPDATE institutions SET status = 'suspended' WHERE status = 'ended';
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_status;
ALTER TABLE institutions ADD CONSTRAINT ck_institutions_status
    CHECK (status IN ('pending', 'active', 'suspended'));
ALTER TABLE institutions DROP COLUMN IF EXISTS data_deleted_at;
ALTER TABLE institutions DROP COLUMN IF EXISTS ended_at;
"""
)


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
