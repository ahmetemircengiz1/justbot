"""Identity: users, memberships, invites, sessions, recovery codes, staff, support grants.

Revision ID: 003
Revises: 002
Covers: Spec 01 §5.1, ARC-020…022, SEC-002, SEC-040, SEC-044, SEC-046, SEC-050, SEC-051

Two scopes protect these tables:
- tenant scope (`app.institution_id`): memberships, invites, support_access_grants;
- user scope (`app.user_id`): user_sessions, recovery_codes, the user's own row
  and their own memberships / staff row.

`users` is not a tenant table (one person may belong to several institutions),
so it is still under FORCE RLS: a session sees its own row and the members of
the current institution, nothing else. Pre-authentication lookups (login by
e-mail) go through the narrow SECURITY DEFINER function `auth_lookup_user`,
which returns only what the login check needs. Runtime UPDATE grants are
column-level: identity columns (id, email, created_at) are never writable by
the app role.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "003"
down_revision = "002"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE OR REPLACE FUNCTION app_current_user() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE
SET search_path = pg_catalog, public, pg_temp
AS $$ SELECT nullif(current_setting('app.user_id', true), '')::uuid $$;
REVOKE ALL ON FUNCTION app_current_user() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_current_user() TO justbot_app, justbot_maint;

-- users ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    email citext NOT NULL,
    password_hash text NOT NULL,
    email_verified_at timestamptz,
    totp_secret_enc bytea,
    totp_enabled_at timestamptz,
    totp_last_step bigint,
    status varchar(16) NOT NULL DEFAULT 'active',
    failed_login_count integer NOT NULL DEFAULT 0,
    lock_level smallint NOT NULL DEFAULT 0,
    locked_until timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_users PRIMARY KEY (id),
    CONSTRAINT uq_users_public_id UNIQUE (public_id),
    CONSTRAINT uq_users_email UNIQUE (email),
    CONSTRAINT ck_users_status CHECK (status IN ('active', 'disabled')),
    CONSTRAINT ck_users_email_shape CHECK (length(email) <= 254 AND email ~ '^[^@\s]+@[^@\s]+$'),
    CONSTRAINT ck_users_failed_login_non_negative CHECK (failed_login_count >= 0),
    CONSTRAINT ck_users_lock_level_range CHECK (lock_level BETWEEN 0 AND 4),
    CONSTRAINT ck_users_totp_pair CHECK (totp_enabled_at IS NULL OR totp_secret_enc IS NOT NULL)
);

-- memberships (tenant) ------------------------------------------------------
CREATE TABLE IF NOT EXISTS memberships (
    id uuid NOT NULL,
    institution_id uuid NOT NULL,
    user_id uuid NOT NULL,
    role varchar(16) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_memberships PRIMARY KEY (id),
    CONSTRAINT fk_memberships_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_memberships_user_id_users FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT uq_memberships_user_id_institution_id UNIQUE (user_id, institution_id),
    CONSTRAINT ck_memberships_role CHECK (role IN ('owner', 'editor', 'viewer'))
);
CREATE INDEX IF NOT EXISTS ix_memberships_institution_id ON memberships (institution_id);

-- invites (tenant) ----------------------------------------------------------
CREATE TABLE IF NOT EXISTS invites (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    email citext NOT NULL,
    role varchar(16) NOT NULL,
    token_hash bytea NOT NULL,
    invited_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    CONSTRAINT pk_invites PRIMARY KEY (id),
    CONSTRAINT uq_invites_public_id UNIQUE (public_id),
    CONSTRAINT uq_invites_token_hash UNIQUE (token_hash),
    CONSTRAINT fk_invites_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_invites_invited_by_users FOREIGN KEY (invited_by) REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT ck_invites_role CHECK (role IN ('owner', 'editor', 'viewer')),
    CONSTRAINT ck_invites_token_hash_length CHECK (octet_length(token_hash) = 32),
    CONSTRAINT ck_invites_lifetime CHECK (expires_at > created_at AND expires_at <= created_at + interval '72 hours')
);
CREATE INDEX IF NOT EXISTS ix_invites_institution_id ON invites (institution_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_invites_open_per_email ON invites (institution_id, email) WHERE used_at IS NULL;

-- user_sessions (user) ------------------------------------------------------
-- One row per refresh token; rows of one login share family_id. A presented
-- token whose row is already rotated means reuse: the whole family is revoked.
CREATE TABLE IF NOT EXISTS user_sessions (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    family_id uuid NOT NULL,
    family_public_id varchar(40) NOT NULL,
    refresh_token_hash bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    rotated_at timestamptz,
    revoked_at timestamptz,
    revoked_reason varchar(32),
    mfa_verified_at timestamptz,
    ip_hash varchar(64),
    user_agent varchar(256),
    CONSTRAINT pk_user_sessions PRIMARY KEY (id),
    CONSTRAINT uq_user_sessions_refresh_token_hash UNIQUE (refresh_token_hash),
    CONSTRAINT fk_user_sessions_user_id_users FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT ck_user_sessions_token_hash_length CHECK (octet_length(refresh_token_hash) = 32),
    CONSTRAINT ck_user_sessions_absolute_lifetime CHECK (expires_at > created_at AND expires_at <= created_at + interval '14 days'),
    CONSTRAINT ck_user_sessions_revoked_reason CHECK (
        revoked_reason IS NULL OR revoked_reason IN ('logout', 'logout_all', 'reuse_detected', 'admin', 'password_change', 'member_removed')
    )
);
CREATE INDEX IF NOT EXISTS ix_user_sessions_user_id ON user_sessions (user_id);
CREATE INDEX IF NOT EXISTS ix_user_sessions_family_id ON user_sessions (family_id);

-- recovery_codes (user) -----------------------------------------------------
CREATE TABLE IF NOT EXISTS recovery_codes (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    code_hash bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    used_at timestamptz,
    CONSTRAINT pk_recovery_codes PRIMARY KEY (id),
    CONSTRAINT fk_recovery_codes_user_id_users FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT uq_recovery_codes_user_id_code_hash UNIQUE (user_id, code_hash),
    CONSTRAINT ck_recovery_codes_code_hash_length CHECK (octet_length(code_hash) = 32)
);

-- platform_staff (separate from institution membership) ---------------------
CREATE TABLE IF NOT EXISTS platform_staff (
    user_id uuid NOT NULL,
    role varchar(16) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_platform_staff PRIMARY KEY (user_id),
    CONSTRAINT fk_platform_staff_user_id_users FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    CONSTRAINT ck_platform_staff_role CHECK (role IN ('support', 'admin'))
);

-- support_access_grants (tenant) --------------------------------------------
CREATE TABLE IF NOT EXISTS support_access_grants (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    staff_user_id uuid,
    granted_by uuid,
    scope varchar(32) NOT NULL,
    reason text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    CONSTRAINT pk_support_access_grants PRIMARY KEY (id),
    CONSTRAINT uq_support_access_grants_public_id UNIQUE (public_id),
    CONSTRAINT fk_support_access_grants_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_support_access_grants_staff_user_id_users FOREIGN KEY (staff_user_id)
        REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT fk_support_access_grants_granted_by_users FOREIGN KEY (granted_by)
        REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT ck_support_access_grants_scope CHECK (scope IN ('metadata', 'content')),
    CONSTRAINT ck_support_access_grants_reason_length CHECK (length(reason) BETWEEN 10 AND 1000),
    CONSTRAINT ck_support_access_grants_lifetime CHECK (
        expires_at > created_at AND expires_at <= created_at + interval '72 hours'
    )
);
CREATE INDEX IF NOT EXISTS ix_support_access_grants_institution_id_staff_user_id
    ON support_access_grants (institution_id, staff_user_id);

-- Row-level security --------------------------------------------------------
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE users FORCE ROW LEVEL SECURITY;
ALTER TABLE memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE memberships FORCE ROW LEVEL SECURITY;
ALTER TABLE invites ENABLE ROW LEVEL SECURITY;
ALTER TABLE invites FORCE ROW LEVEL SECURITY;
ALTER TABLE user_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_sessions FORCE ROW LEVEL SECURITY;
ALTER TABLE recovery_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE recovery_codes FORCE ROW LEVEL SECURITY;
ALTER TABLE platform_staff ENABLE ROW LEVEL SECURITY;
ALTER TABLE platform_staff FORCE ROW LEVEL SECURITY;
ALTER TABLE support_access_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE support_access_grants FORCE ROW LEVEL SECURITY;

-- users: self, or a member of the current institution (memberships is itself
-- tenant-scoped, so the subquery only sees the current institution).
DROP POLICY IF EXISTS users_visible ON users;
CREATE POLICY users_visible ON users FOR SELECT TO justbot_app
    USING (
        id = app_current_user()
        OR id IN (SELECT m.user_id FROM memberships m WHERE m.institution_id = app_current_institution())
    );
DROP POLICY IF EXISTS users_self_insert ON users;
CREATE POLICY users_self_insert ON users FOR INSERT TO justbot_app WITH CHECK (id = app_current_user());
DROP POLICY IF EXISTS users_self_update ON users;
CREATE POLICY users_self_update ON users FOR UPDATE TO justbot_app
    USING (id = app_current_user()) WITH CHECK (id = app_current_user());
-- Migration owner: SECURITY DEFINER lookups run as this role.
DROP POLICY IF EXISTS users_owner ON users;
CREATE POLICY users_owner ON users FOR SELECT TO justbot_owner USING (true);
DROP POLICY IF EXISTS user_sessions_owner ON user_sessions;
CREATE POLICY user_sessions_owner ON user_sessions FOR SELECT TO justbot_owner USING (true);
DROP POLICY IF EXISTS invites_owner ON invites;
CREATE POLICY invites_owner ON invites FOR SELECT TO justbot_owner USING (true);
DROP POLICY IF EXISTS users_maint ON users;
CREATE POLICY users_maint ON users FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS memberships_tenant ON memberships;
CREATE POLICY memberships_tenant ON memberships FOR ALL TO justbot_app
    USING (institution_id = app_current_institution())
    WITH CHECK (institution_id = app_current_institution());
-- A signed-in user lists their own institutions before choosing one. Only
-- without a tenant: inside a tenant session, rows of other institutions must
-- never mix into tenant queries (e.g. the last-owner count).
DROP POLICY IF EXISTS memberships_self_read ON memberships;
CREATE POLICY memberships_self_read ON memberships FOR SELECT TO justbot_app
    USING (app_current_institution() IS NULL AND user_id = app_current_user());
DROP POLICY IF EXISTS memberships_maint ON memberships;
CREATE POLICY memberships_maint ON memberships FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS invites_tenant ON invites;
CREATE POLICY invites_tenant ON invites FOR ALL TO justbot_app
    USING (institution_id = app_current_institution())
    WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS invites_maint ON invites;
CREATE POLICY invites_maint ON invites FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS user_sessions_self ON user_sessions;
CREATE POLICY user_sessions_self ON user_sessions FOR ALL TO justbot_app
    USING (user_id = app_current_user()) WITH CHECK (user_id = app_current_user());
DROP POLICY IF EXISTS user_sessions_maint ON user_sessions;
CREATE POLICY user_sessions_maint ON user_sessions FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS recovery_codes_self ON recovery_codes;
CREATE POLICY recovery_codes_self ON recovery_codes FOR ALL TO justbot_app
    USING (user_id = app_current_user()) WITH CHECK (user_id = app_current_user());
DROP POLICY IF EXISTS recovery_codes_maint ON recovery_codes;
CREATE POLICY recovery_codes_maint ON recovery_codes FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS platform_staff_self_read ON platform_staff;
CREATE POLICY platform_staff_self_read ON platform_staff FOR SELECT TO justbot_app
    USING (user_id = app_current_user());
DROP POLICY IF EXISTS platform_staff_maint ON platform_staff;
CREATE POLICY platform_staff_maint ON platform_staff FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS support_access_grants_tenant ON support_access_grants;
CREATE POLICY support_access_grants_tenant ON support_access_grants FOR ALL TO justbot_app
    USING (institution_id = app_current_institution())
    WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS support_access_grants_maint ON support_access_grants;
CREATE POLICY support_access_grants_maint ON support_access_grants FOR ALL TO justbot_maint
    USING (true) WITH CHECK (true);

-- Privileges: least privilege, column-level UPDATE ----------------------------
REVOKE ALL ON users, memberships, invites, user_sessions, recovery_codes, platform_staff, support_access_grants FROM PUBLIC;

-- No SELECT on password_hash / totp_secret_enc / totp_last_step: co-members are
-- visible, their secrets are not. A user reads their own via auth_user_secrets().
GRANT INSERT ON users TO justbot_app;
GRANT SELECT (id, public_id, email, email_verified_at, totp_enabled_at, status, failed_login_count,
              lock_level, locked_until, created_at, updated_at) ON users TO justbot_app;
GRANT UPDATE (password_hash, email_verified_at, totp_secret_enc, totp_enabled_at, totp_last_step,
              failed_login_count, lock_level, locked_until, updated_at) ON users TO justbot_app;
GRANT SELECT, INSERT, DELETE ON memberships TO justbot_app;
GRANT UPDATE (role, updated_at) ON memberships TO justbot_app;
GRANT SELECT, INSERT, DELETE ON invites TO justbot_app;
GRANT UPDATE (used_at) ON invites TO justbot_app;
GRANT SELECT, INSERT ON user_sessions TO justbot_app;
GRANT UPDATE (last_used_at, rotated_at, revoked_at, revoked_reason, mfa_verified_at) ON user_sessions TO justbot_app;
GRANT SELECT, INSERT, DELETE ON recovery_codes TO justbot_app;
GRANT UPDATE (used_at) ON recovery_codes TO justbot_app;
GRANT SELECT ON platform_staff TO justbot_app;
GRANT SELECT, INSERT ON support_access_grants TO justbot_app;
GRANT UPDATE (revoked_at) ON support_access_grants TO justbot_app;

GRANT SELECT, INSERT, UPDATE, DELETE
    ON users, memberships, invites, user_sessions, recovery_codes, platform_staff, support_access_grants
    TO justbot_maint;

-- Pre-authentication lookup (login). Returns only what the password check needs;
-- the caller cannot enumerate users, read TOTP secrets or other columns.
CREATE OR REPLACE FUNCTION auth_lookup_user(p_email text)
RETURNS TABLE (user_id uuid, password_hash text, status varchar, email_verified boolean,
               locked_until timestamptz, totp_enabled boolean)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT u.id, u.password_hash, u.status, u.email_verified_at IS NOT NULL, u.locked_until,
           u.totp_enabled_at IS NOT NULL
      FROM public.users u
     WHERE u.email = p_email::public.citext
$$;
REVOKE ALL ON FUNCTION auth_lookup_user(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_lookup_user(text) TO justbot_app;

-- The signed-in user's own secrets (password change, TOTP check). Self only.
CREATE OR REPLACE FUNCTION auth_user_secrets()
RETURNS TABLE (password_hash text, totp_secret_enc bytea, totp_last_step bigint)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT u.password_hash, u.totp_secret_enc, u.totp_last_step
      FROM public.users u
     WHERE u.id = public.app_current_user()
$$;
REVOKE ALL ON FUNCTION auth_user_secrets() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_user_secrets() TO justbot_app;

-- Refresh: the caller holds only the token. Returns the owning user and family
-- so the service can open a user-scoped session; also finds rotated or revoked
-- rows, which is how reuse is detected.
CREATE OR REPLACE FUNCTION auth_lookup_refresh(p_token_hash bytea)
RETURNS TABLE (session_id uuid, user_id uuid, family_id uuid, expires_at timestamptz,
               last_used_at timestamptz, rotated_at timestamptz, revoked_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT s.id, s.user_id, s.family_id, s.expires_at, s.last_used_at, s.rotated_at, s.revoked_at
      FROM public.user_sessions s
     WHERE s.refresh_token_hash = p_token_hash
$$;
REVOKE ALL ON FUNCTION auth_lookup_refresh(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_lookup_refresh(bytea) TO justbot_app;

-- Invite acceptance: the invitee holds only the token; returns the institution
-- so the service can open a tenant-scoped session for the rest of the flow.
CREATE OR REPLACE FUNCTION auth_lookup_invite(p_token_hash bytea)
RETURNS TABLE (invite_id uuid, institution_id uuid, email citext, role varchar,
               expires_at timestamptz, used_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT i.id, i.institution_id, i.email, i.role, i.expires_at, i.used_at
      FROM public.invites i
     WHERE i.token_hash = p_token_hash
$$;
REVOKE ALL ON FUNCTION auth_lookup_invite(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION auth_lookup_invite(bytea) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS auth_lookup_invite(bytea);
DROP FUNCTION IF EXISTS auth_lookup_refresh(bytea);
DROP FUNCTION IF EXISTS auth_user_secrets();
DROP FUNCTION IF EXISTS auth_lookup_user(text);
DROP POLICY IF EXISTS users_visible ON users;
DROP TABLE IF EXISTS support_access_grants;
DROP TABLE IF EXISTS platform_staff;
DROP TABLE IF EXISTS recovery_codes;
DROP TABLE IF EXISTS user_sessions;
DROP TABLE IF EXISTS invites;
DROP TABLE IF EXISTS memberships;
DROP TABLE IF EXISTS users;
DROP FUNCTION IF EXISTS app_current_user();
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
