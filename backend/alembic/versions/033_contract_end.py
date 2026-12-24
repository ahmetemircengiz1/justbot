"""Contract end (SEC-135, #174; decision record 2026-12-24-sozlesme-sonu).

`institutions.status` gains `ended`: set by a platform admin when the contract ends
(`ended_at`); every lookup that wants `active` (keys, widgets, crawl, the panel) refuses it at
once. After the export window the worker deletes the institution's data in its own tenant
session, as the app role, and stamps `data_deleted_at`; the row itself stays as the anchor of
the audit chain (audit_log rows keep their RESTRICT key).

The app role gets DELETE on the four tenant tables it could not delete from before (API keys,
usage, support grants), and only for an ended institution: a RESTRICTIVE policy, so no other
request path can use the new grant. `ended_institutions_due` lists the institutions whose
window is over, until their owners were told (`owners_notified_at`), to a session with no
tenant set (the worker); the owner role reads ended rows for it and for the worker's other due
lists, which now skip an ended institution.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "033"
down_revision = "032"
branch_labels = None
depends_on = None

NEW_DELETES = ("api_keys", "usage_daily", "usage_reports", "support_access_grants")

# The worker's due lists skip an ended institution: no job, rebuild or gap pass (and no provider
# spend) for a customer whose contract ended, and nothing writes its rows while they are deleted.
# The owner role (these definers) reads ended rows through institutions_owner_ended_read.
DUE_SKIPPING_ENDED = r"""
CREATE OR REPLACE FUNCTION jobs_due(p_idle interval, p_limit integer)
RETURNS TABLE (job_id uuid, institution_id uuid)
LANGUAGE sql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    WITH due AS (
        SELECT j.id
          FROM public.jobs j
         WHERE j.state NOT IN ('done', 'failed')
           AND NOT EXISTS (SELECT 1 FROM public.institutions i WHERE i.id = j.institution_id AND i.status = 'ended')
           AND ((j.locked_until IS NOT NULL AND j.locked_until <= now())
                OR (j.locked_until IS NULL AND j.updated_at <= now() - greatest(p_idle, interval '0')))
         ORDER BY coalesce(j.locked_until, j.updated_at), j.id
         LIMIT least(greatest(p_limit, 0), 1000)
           FOR UPDATE SKIP LOCKED
    )
    UPDATE public.jobs j
       SET locked_until = NULL, updated_at = now()
      FROM due
     WHERE j.id = due.id
    RETURNING j.id, j.institution_id
$$;
REVOKE ALL ON FUNCTION jobs_due(interval, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION jobs_due(interval, integer) TO justbot_app;

CREATE OR REPLACE FUNCTION stale_vocabularies(p_limit integer)
RETURNS TABLE (institution_id uuid, bot_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT b.institution_id, b.id
      FROM public.bots b
     WHERE b.vocabulary_version <> b.content_version
       AND NOT EXISTS (SELECT 1 FROM public.institutions i WHERE i.id = b.institution_id AND i.status = 'ended')
     ORDER BY b.updated_at, b.id
     LIMIT least(greatest(p_limit, 0), 1000)
$$;
REVOKE ALL ON FUNCTION stale_vocabularies(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION stale_vocabularies(integer) TO justbot_app;

CREATE OR REPLACE FUNCTION knowledge_gap_backlog(p_limit integer)
RETURNS TABLE (institution_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT pending.institution_id
      FROM (
        SELECT m.institution_id, m.created_at
          FROM public.messages m
          LEFT JOIN public.feedback f ON f.message_id = m.id
         WHERE m.role = 'assistant'
           AND NOT EXISTS (SELECT 1 FROM public.institutions i WHERE i.id = m.institution_id AND i.status = 'ended')
           AND (m.refusal_reason IN ('low_relevance', 'model_no_answer', 'grounding_failed', 'out_of_scope')
                OR f.rating = 'down')
           AND EXISTS (SELECT 1 FROM public.conversations c WHERE c.id = m.conversation_id AND c.expires_at > now())
           AND NOT EXISTS (SELECT 1 FROM public.knowledge_gap_members g WHERE g.answer_message_id = m.id)
           -- Only for the worker's pass, which runs with no tenant: a tenant session (every request)
           -- learns nothing of other institutions from it.
           AND nullif(current_setting('app.institution_id', true), '') IS NULL
      ) pending
     GROUP BY pending.institution_id
     ORDER BY max(pending.created_at) DESC, pending.institution_id
     LIMIT least(greatest(p_limit, 0), 1000)
$$;
REVOKE ALL ON FUNCTION knowledge_gap_backlog(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION knowledge_gap_backlog(integer) TO justbot_app;

CREATE OR REPLACE FUNCTION stale_bot_profiles(p_limit integer, p_model text)
RETURNS TABLE (institution_id uuid, bot_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT b.institution_id, b.id
      FROM public.bots b
     WHERE (b.profile_version IS DISTINCT FROM b.content_version OR b.profile_model IS DISTINCT FROM p_model)
       AND NOT EXISTS (SELECT 1 FROM public.institutions i WHERE i.id = b.institution_id AND i.status = 'ended')
     ORDER BY random() -- bots that cannot be built yet never crowd out the others
     LIMIT least(greatest(p_limit, 0), 1000)
$$;
REVOKE ALL ON FUNCTION stale_bot_profiles(integer, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION stale_bot_profiles(integer, text) TO justbot_app;
"""

# As migrations 009, 013, 022 and 024 left them.
DUE_BEFORE = r"""
CREATE OR REPLACE FUNCTION jobs_due(p_idle interval, p_limit integer)
RETURNS TABLE (job_id uuid, institution_id uuid)
LANGUAGE sql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    WITH due AS (
        SELECT j.id
          FROM public.jobs j
         WHERE j.state NOT IN ('done', 'failed')
           AND ((j.locked_until IS NOT NULL AND j.locked_until <= now())
                OR (j.locked_until IS NULL AND j.updated_at <= now() - greatest(p_idle, interval '0')))
         ORDER BY coalesce(j.locked_until, j.updated_at), j.id
         LIMIT least(greatest(p_limit, 0), 1000)
           FOR UPDATE SKIP LOCKED
    )
    UPDATE public.jobs j
       SET locked_until = NULL, updated_at = now()
      FROM due
     WHERE j.id = due.id
    RETURNING j.id, j.institution_id
$$;
REVOKE ALL ON FUNCTION jobs_due(interval, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION jobs_due(interval, integer) TO justbot_app;

CREATE OR REPLACE FUNCTION stale_vocabularies(p_limit integer)
RETURNS TABLE (institution_id uuid, bot_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT b.institution_id, b.id
      FROM public.bots b
     WHERE b.vocabulary_version <> b.content_version
     ORDER BY b.updated_at, b.id
     LIMIT least(greatest(p_limit, 0), 1000)
$$;
REVOKE ALL ON FUNCTION stale_vocabularies(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION stale_vocabularies(integer) TO justbot_app;

CREATE OR REPLACE FUNCTION knowledge_gap_backlog(p_limit integer)
RETURNS TABLE (institution_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT pending.institution_id
      FROM (
        SELECT m.institution_id, m.created_at
          FROM public.messages m
          LEFT JOIN public.feedback f ON f.message_id = m.id
         WHERE m.role = 'assistant'
           AND (m.refusal_reason IN ('low_relevance', 'model_no_answer', 'grounding_failed', 'out_of_scope')
                OR f.rating = 'down')
           AND EXISTS (SELECT 1 FROM public.conversations c WHERE c.id = m.conversation_id AND c.expires_at > now())
           AND NOT EXISTS (SELECT 1 FROM public.knowledge_gap_members g WHERE g.answer_message_id = m.id)
           -- Only for the worker's pass, which runs with no tenant: a tenant session (every request)
           -- learns nothing of other institutions from it.
           AND nullif(current_setting('app.institution_id', true), '') IS NULL
      ) pending
     GROUP BY pending.institution_id
     ORDER BY max(pending.created_at) DESC, pending.institution_id
     LIMIT least(greatest(p_limit, 0), 1000)
$$;
REVOKE ALL ON FUNCTION knowledge_gap_backlog(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION knowledge_gap_backlog(integer) TO justbot_app;

CREATE OR REPLACE FUNCTION stale_bot_profiles(p_limit integer, p_model text)
RETURNS TABLE (institution_id uuid, bot_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT b.institution_id, b.id
      FROM public.bots b
     WHERE b.profile_version IS DISTINCT FROM b.content_version OR b.profile_model IS DISTINCT FROM p_model
     ORDER BY random() -- bots that cannot be built yet never crowd out the others
     LIMIT least(greatest(p_limit, 0), 1000)
$$;
REVOKE ALL ON FUNCTION stale_bot_profiles(integer, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION stale_bot_profiles(integer, text) TO justbot_app;
"""

UPGRADE = (
    r"""
ALTER TABLE institutions ADD COLUMN IF NOT EXISTS ended_at timestamptz;
ALTER TABLE institutions ADD COLUMN IF NOT EXISTS data_deleted_at timestamptz;
ALTER TABLE institutions ADD COLUMN IF NOT EXISTS owners_notified_at timestamptz;
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_status;
ALTER TABLE institutions ADD CONSTRAINT ck_institutions_status
    CHECK (status IN ('pending', 'active', 'suspended', 'ended'));
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_ended;
ALTER TABLE institutions ADD CONSTRAINT ck_institutions_ended
    CHECK ((status = 'ended') = (ended_at IS NOT NULL)
           AND (data_deleted_at IS NULL OR status = 'ended')
           AND (owners_notified_at IS NULL OR data_deleted_at IS NOT NULL));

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
         WHERE i.status = 'ended' AND i.owners_notified_at IS NULL
           AND i.ended_at <= now() - make_interval(days => greatest(p_window_days, 1))
         ORDER BY i.ended_at;
END
$$;
REVOKE ALL ON FUNCTION ended_institutions_due(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ended_institutions_due(integer) TO justbot_app;
"""
    + DUE_SKIPPING_ENDED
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
    + DUE_BEFORE
    + r"""
DROP FUNCTION IF EXISTS ended_institutions_due(integer);
DROP POLICY IF EXISTS institutions_owner_ended_read ON institutions;
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_ended;
-- Without `ended`, an ended institution stays closed as suspended (nothing answers either way);
-- its data, if not deleted yet, is then no longer due for the purge.
ALTER TABLE institutions NO FORCE ROW LEVEL SECURITY;
UPDATE institutions SET status = 'suspended' WHERE status = 'ended';
ALTER TABLE institutions FORCE ROW LEVEL SECURITY;
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_status;
ALTER TABLE institutions ADD CONSTRAINT ck_institutions_status
    CHECK (status IN ('pending', 'active', 'suspended'));
ALTER TABLE institutions DROP COLUMN IF EXISTS owners_notified_at;
ALTER TABLE institutions DROP COLUMN IF EXISTS data_deleted_at;
ALTER TABLE institutions DROP COLUMN IF EXISTS ended_at;
"""
)


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
