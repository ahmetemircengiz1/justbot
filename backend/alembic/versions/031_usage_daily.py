"""Daily usage per bot (OPS-080, OPS-081, #161; decision record 2026-12-21-kullanim-raporu).

- `usage_daily`: one row per institution, bot and local day: questions, answers by outcome,
  refusals that never reached the LLM, cache hits, tokens and the cost at the list price of the
  day it was computed (NULL while no price is set). The worker recomputes the last days from
  the messages and traces every hour (an upsert, idempotent), so the figures outlive the
  retention purge. No bot foreign key: a deleted bot's usage stays in the month's totals.
- `usage_reports`: the monthly summary mails sent, one row per institution and month; the row
  is written before the mail, so a summary is mailed at most once.
- `usage_institutions()` names the institutions to compute (ids, nothing else), for the worker's
  pass only, which runs with no tenant; it runs as the schema owner, which FORCE RLS binds too:
  migration 017 lets it read active institutions, the policy below suspended ones.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "031"
down_revision = "030"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS usage_daily (
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    day date NOT NULL,
    questions integer NOT NULL DEFAULT 0,
    answered integer NOT NULL DEFAULT 0,
    refused integer NOT NULL DEFAULT 0,
    refused_without_llm integer NOT NULL DEFAULT 0,
    search_only integer NOT NULL DEFAULT 0,
    interrupted integer NOT NULL DEFAULT 0,
    cache_hits integer NOT NULL DEFAULT 0,
    tokens_in bigint NOT NULL DEFAULT 0,
    tokens_out bigint NOT NULL DEFAULT 0,
    cost_micro_usd bigint,
    computed_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_usage_daily PRIMARY KEY (institution_id, bot_id, day),
    CONSTRAINT fk_usage_daily_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT ck_usage_daily_counts CHECK (
        questions >= 0 AND answered >= 0 AND refused >= 0 AND refused_without_llm BETWEEN 0 AND refused
        AND search_only >= 0 AND interrupted >= 0 AND cache_hits >= 0 AND tokens_in >= 0 AND tokens_out >= 0
        AND (cost_micro_usd IS NULL OR cost_micro_usd >= 0)
    )
);
CREATE INDEX IF NOT EXISTS ix_usage_daily_institution_id_day ON usage_daily (institution_id, day);
ALTER TABLE usage_daily ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage_daily FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS usage_daily_tenant ON usage_daily;
CREATE POLICY usage_daily_tenant ON usage_daily FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
REVOKE ALL ON usage_daily FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON usage_daily TO justbot_app;

CREATE TABLE IF NOT EXISTS usage_reports (
    institution_id uuid NOT NULL,
    period varchar(7) NOT NULL,
    sent_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_usage_reports PRIMARY KEY (institution_id, period),
    CONSTRAINT fk_usage_reports_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT ck_usage_reports_period CHECK (period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$')
);
ALTER TABLE usage_reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage_reports FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS usage_reports_tenant ON usage_reports;
CREATE POLICY usage_reports_tenant ON usage_reports FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
REVOKE ALL ON usage_reports FROM PUBLIC;
GRANT SELECT, INSERT ON usage_reports TO justbot_app;

DROP POLICY IF EXISTS institutions_owner_suspended_usage ON institutions;
CREATE POLICY institutions_owner_suspended_usage ON institutions FOR SELECT TO justbot_owner
    USING (status = 'suspended');

CREATE OR REPLACE FUNCTION usage_institutions()
RETURNS TABLE (institution_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT i.id
      FROM public.institutions i
     WHERE i.status IN ('active', 'suspended')
       -- Only for the worker's pass, which runs with no tenant: a tenant session learns nothing
       -- of other institutions from it.
       AND nullif(current_setting('app.institution_id', true), '') IS NULL
     ORDER BY i.id
$$;
REVOKE ALL ON FUNCTION usage_institutions() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION usage_institutions() TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS usage_institutions();
DROP POLICY IF EXISTS institutions_owner_suspended_usage ON institutions;
DROP TABLE IF EXISTS usage_reports;
DROP TABLE IF EXISTS usage_daily;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
