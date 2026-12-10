"""Job state machine in the database, and the recovery lookup (ARC-011, Spec 02 §12).

- A trigger refuses any state change the state machine does not allow, for
  every role: the same table as `app/services/content/job_states.py` (a test
  compares the two pair by pair).
- Workers act inside one institution's tenant session, so they cannot list
  jobs across institutions. The narrow SECURITY DEFINER function `jobs_due`
  returns only the ids of unfinished jobs whose lease ran out, or that sat
  queued without one, and stamps them so each is handed out once per idle
  window: the recovery loop re-enqueues those, and the claim itself then runs
  in the job's own tenant session.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "009"
down_revision = "008"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE OR REPLACE FUNCTION jobs_check_transition()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
DECLARE
    path text[];
    here integer;
BEGIN
    IF NEW.state = OLD.state THEN
        RETURN NEW;
    END IF;
    path := CASE OLD.kind
        WHEN 'ingest' THEN ARRAY['queued', 'sniffing', 'parsing', 'chunking', 'scanning', 'embedding', 'indexing', 'done']
        WHEN 'reembed' THEN ARRAY['queued', 'embedding', 'indexing', 'done']
        WHEN 'delete' THEN ARRAY['queued', 'indexing', 'done']
    END;
    here := array_position(path, OLD.state);
    IF here IS NOT NULL AND OLD.state <> 'done' AND (
        NEW.state = 'failed'
        OR (NEW.state = 'queued' AND OLD.state <> 'queued')
        OR path[here + 1] = NEW.state
    ) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'job state change not allowed' USING ERRCODE = 'check_violation';
END
$$;
REVOKE ALL ON FUNCTION jobs_check_transition() FROM PUBLIC;

DROP TRIGGER IF EXISTS jobs_transition ON jobs;
CREATE TRIGGER jobs_transition BEFORE UPDATE OF state ON jobs
    FOR EACH ROW EXECUTE FUNCTION jobs_check_transition();

-- jobs is under FORCE RLS, which binds the owner role too: the definer below sees and
-- stamps unfinished jobs only, and may not change their state.
DROP POLICY IF EXISTS jobs_owner_due ON jobs;
CREATE POLICY jobs_owner_due ON jobs FOR SELECT TO justbot_owner USING (state NOT IN ('done', 'failed'));
DROP POLICY IF EXISTS jobs_owner_stamp ON jobs;
CREATE POLICY jobs_owner_stamp ON jobs FOR UPDATE TO justbot_owner
    USING (state NOT IN ('done', 'failed')) WITH CHECK (state NOT IN ('done', 'failed'));

-- Due: the lease ran out, or the job sat queued without a lease for p_idle. Each returned
-- row is stamped (lease cleared, updated_at now), so it is handed out again only after
-- another p_idle, however long the backlog. Times are the database clock.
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
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS jobs_due(interval, integer);
DROP POLICY IF EXISTS jobs_owner_stamp ON jobs;
DROP POLICY IF EXISTS jobs_owner_due ON jobs;
DROP TRIGGER IF EXISTS jobs_transition ON jobs;
DROP FUNCTION IF EXISTS jobs_check_transition();
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
