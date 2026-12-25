"""Scheduled jobs (OPS-060, SEC-132, #163; decision record 2026-12-21-zamanlanmis-isler).

`scheduled_jobs`: one row per periodic worker job. A worker runs a job only after claiming its
lease (free, and the last start at least most of an interval ago), so across workers a job runs
once per interval and never twice at the same time; a worker that dies mid-run lets the lease
lapse. `holder` is the running claim's token; `seen_at`, when a worker last said it runs the
job; `backlog_since`, since when its passes stop on their budget with work left. The row also tells the operators when the job last succeeded (`/metrics`, OPS-030).

`purge_expired_identity`: the daily cleanup of Spec 07 section 8. Sessions and invites 30 days
past their expiry go (kept that long for an incident review); no other row. The owner role
may delete only those rows (FORCE RLS), and only a session with no tenant set calls it.

No tenant data: only sessions with no tenant set (the worker, the metrics endpoint) read or
write it.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "032"
down_revision = "031"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS scheduled_jobs (
    name varchar(40) NOT NULL,
    every_seconds integer NOT NULL,
    holder uuid,
    lease_until timestamptz,
    last_started_at timestamptz,
    last_ok_at timestamptz,
    last_failed_at timestamptz,
    seen_at timestamptz NOT NULL DEFAULT now(),
    backlog_since timestamptz,
    CONSTRAINT pk_scheduled_jobs PRIMARY KEY (name),
    CONSTRAINT ck_scheduled_jobs_name CHECK (name ~ '^[a-z][a-z0-9_]{0,39}$'),
    CONSTRAINT ck_scheduled_jobs_every CHECK (every_seconds BETWEEN 1 AND 2678400)
);
ALTER TABLE scheduled_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE scheduled_jobs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS scheduled_jobs_platform ON scheduled_jobs;
CREATE POLICY scheduled_jobs_platform ON scheduled_jobs FOR ALL TO justbot_app
    USING (app_current_institution() IS NULL) WITH CHECK (app_current_institution() IS NULL);
REVOKE ALL ON scheduled_jobs FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON scheduled_jobs TO justbot_app;

DROP POLICY IF EXISTS user_sessions_owner_expired_delete ON user_sessions;
CREATE POLICY user_sessions_owner_expired_delete ON user_sessions FOR DELETE TO justbot_owner
    USING (expires_at < now() - interval '30 days');
DROP POLICY IF EXISTS invites_owner_expired_delete ON invites;
CREATE POLICY invites_owner_expired_delete ON invites FOR DELETE TO justbot_owner
    USING (expires_at < now() - interval '30 days');

CREATE OR REPLACE FUNCTION purge_expired_identity(p_limit integer) RETURNS integer
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    n_sessions integer;
    n_invites integer;
    cap integer := least(greatest(p_limit, 0), 10000);
BEGIN
    IF public.app_current_institution() IS NOT NULL THEN
        RETURN 0;
    END IF;
    DELETE FROM public.user_sessions WHERE id IN (
        SELECT id FROM public.user_sessions WHERE expires_at < now() - interval '30 days'
         ORDER BY expires_at LIMIT cap);
    GET DIAGNOSTICS n_sessions = ROW_COUNT;
    DELETE FROM public.invites WHERE id IN (
        SELECT id FROM public.invites WHERE expires_at < now() - interval '30 days'
         ORDER BY expires_at LIMIT cap);
    GET DIAGNOSTICS n_invites = ROW_COUNT;
    RETURN n_sessions + n_invites;
END
$$;
REVOKE ALL ON FUNCTION purge_expired_identity(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION purge_expired_identity(integer) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS purge_expired_identity(integer);
DROP POLICY IF EXISTS invites_owner_expired_delete ON invites;
DROP POLICY IF EXISTS user_sessions_owner_expired_delete ON user_sessions;
DROP TABLE IF EXISTS scheduled_jobs;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
