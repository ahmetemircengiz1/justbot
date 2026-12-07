"""Support access grants: staff see their own grants; owners find a staff member (SEC-050, SEC-051).

- `support_access_grants_staff_read`: a staff member lists the grants made
  to them, only in sessions without a tenant (never widens a tenant session).
- `support_staff_lookup(email)`: an owner of the current institution turns a
  staff e-mail into the staff user id to grant access to. SECURITY DEFINER
  because owners cannot read `platform_staff`; answers NULL unless the caller
  is an owner of the session's institution and the address is platform staff.
- `support_staff_email(id)`: the reverse for the owner's grant list, only for
  staff holding a grant in the caller's institution.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "007"
down_revision = "006"
branch_labels = None
depends_on = None

UPGRADE = r"""
DROP POLICY IF EXISTS support_access_grants_staff_read ON support_access_grants;
CREATE POLICY support_access_grants_staff_read ON support_access_grants FOR SELECT TO justbot_app
    USING (app_current_institution() IS NULL AND staff_user_id = app_current_user());

-- The definer runs as the owner role, which FORCE RLS binds too: it may read
-- platform_staff and the caller's own membership.
DROP POLICY IF EXISTS platform_staff_owner_read ON platform_staff;
CREATE POLICY platform_staff_owner_read ON platform_staff FOR SELECT TO justbot_owner USING (true);
DROP POLICY IF EXISTS memberships_owner_read ON memberships;
CREATE POLICY memberships_owner_read ON memberships FOR SELECT TO justbot_owner
    USING (user_id = app_current_user() AND institution_id = app_current_institution());

CREATE OR REPLACE FUNCTION support_staff_lookup(p_email text)
RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT s.user_id
      FROM public.platform_staff s
      JOIN public.users u ON u.id = s.user_id
     WHERE u.email = p_email::public.citext
       AND u.status = 'active'
       AND EXISTS (
           SELECT 1 FROM public.memberships m
            WHERE m.user_id = public.app_current_user()
              AND m.institution_id = public.app_current_institution()
              AND m.role = 'owner'
       )
$$;
REVOKE ALL ON FUNCTION support_staff_lookup(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION support_staff_lookup(text) TO justbot_app;

-- The reverse, for the owner's grant list: a staff address only for a staff
-- member that holds (or held) a grant in the caller's own institution.
DROP POLICY IF EXISTS support_access_grants_owner_read ON support_access_grants;
CREATE POLICY support_access_grants_owner_read ON support_access_grants FOR SELECT TO justbot_owner
    USING (institution_id = app_current_institution());
CREATE OR REPLACE FUNCTION support_staff_email(p_staff uuid)
RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT u.email::text
      FROM public.users u
     WHERE u.id = p_staff
       AND EXISTS (
           SELECT 1 FROM public.support_access_grants g
            WHERE g.staff_user_id = p_staff
              AND g.institution_id = public.app_current_institution()
       )
       AND EXISTS (
           SELECT 1 FROM public.memberships m
            WHERE m.user_id = public.app_current_user()
              AND m.institution_id = public.app_current_institution()
              AND m.role = 'owner'
       )
$$;
REVOKE ALL ON FUNCTION support_staff_email(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION support_staff_email(uuid) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS support_staff_email(uuid);
DROP POLICY IF EXISTS support_access_grants_owner_read ON support_access_grants;
DROP FUNCTION IF EXISTS support_staff_lookup(text);
DROP POLICY IF EXISTS memberships_owner_read ON memberships;
DROP POLICY IF EXISTS platform_staff_owner_read ON platform_staff;
DROP POLICY IF EXISTS support_access_grants_staff_read ON support_access_grants;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
