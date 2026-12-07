"""Platform staff access to institutions (SEC-040, SEC-050, ARC-030).

`app_is_platform_staff(role)` answers from the caller's own `platform_staff`
row (the existing self-read policy is enough, so it runs with invoker rights).
Staff may read every institution; only `admin` staff may create or update
one, and never the platform tenant itself. The staff policies hold only in
sessions without a tenant: inside a tenant session they must not widen
tenant queries to other institutions (policies are OR-ed). No policy is added on any other
tenant table: staff still cannot see conversations, messages or documents.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "005"
down_revision = "004"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE OR REPLACE FUNCTION app_is_platform_staff(p_role text DEFAULT NULL)
RETURNS boolean
LANGUAGE sql STABLE
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.platform_staff s
         WHERE s.user_id = public.app_current_user()
           AND (p_role IS NULL OR s.role = p_role)
    )
$$;
REVOKE ALL ON FUNCTION app_is_platform_staff(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_is_platform_staff(text) TO justbot_app;

DROP POLICY IF EXISTS institutions_staff_read ON institutions;
CREATE POLICY institutions_staff_read ON institutions FOR SELECT TO justbot_app
    USING (app_current_institution() IS NULL AND app_is_platform_staff());
DROP POLICY IF EXISTS institutions_staff_insert ON institutions;
CREATE POLICY institutions_staff_insert ON institutions FOR INSERT TO justbot_app
    WITH CHECK (app_current_institution() IS NULL AND app_is_platform_staff('admin')
                AND id <> '00000000-0000-7000-8000-000000000001'::uuid);
DROP POLICY IF EXISTS institutions_staff_update ON institutions;
CREATE POLICY institutions_staff_update ON institutions FOR UPDATE TO justbot_app
    USING (app_current_institution() IS NULL AND app_is_platform_staff('admin')
           AND id <> '00000000-0000-7000-8000-000000000001'::uuid)
    WITH CHECK (app_current_institution() IS NULL AND app_is_platform_staff('admin')
                AND id <> '00000000-0000-7000-8000-000000000001'::uuid);
"""

DOWNGRADE = r"""
DROP POLICY IF EXISTS institutions_staff_update ON institutions;
DROP POLICY IF EXISTS institutions_staff_insert ON institutions;
DROP POLICY IF EXISTS institutions_staff_read ON institutions;
DROP FUNCTION IF EXISTS app_is_platform_staff(text);
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
