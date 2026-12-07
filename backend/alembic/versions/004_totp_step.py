"""TOTP replay protection: consume a time step atomically (SEC-044).

The app role cannot read `users.totp_last_step` (it is a secret column), so
an `UPDATE ... WHERE totp_last_step < :step` is not allowed for it. This
narrow SECURITY DEFINER function does exactly that one compare-and-set for
the signed-in user only: it returns true when the step is newer than the last
accepted one (and records it), false for a replayed or older step.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "004"
down_revision = "003"
branch_labels = None
depends_on = None

UPGRADE = r"""
-- users is under FORCE RLS, which binds the owner role too: the definer below
-- may update only the row of the user the session is scoped to.
DROP POLICY IF EXISTS users_owner_totp_step ON users;
CREATE POLICY users_owner_totp_step ON users FOR UPDATE TO justbot_owner
    USING (id = app_current_user()) WITH CHECK (id = app_current_user());

CREATE OR REPLACE FUNCTION auth_consume_totp_step(p_step bigint)
RETURNS boolean
LANGUAGE sql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    WITH consumed AS (
        UPDATE public.users u
           SET totp_last_step = p_step, updated_at = now()
         WHERE u.id = public.app_current_user()
           AND p_step >= 0
           AND (u.totp_last_step IS NULL OR u.totp_last_step < p_step)
        RETURNING 1
    )
    SELECT EXISTS (SELECT 1 FROM consumed)
$$;
REVOKE ALL ON FUNCTION auth_consume_totp_step(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_consume_totp_step(bigint) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS auth_consume_totp_step(bigint);
DROP POLICY IF EXISTS users_owner_totp_step ON users;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
