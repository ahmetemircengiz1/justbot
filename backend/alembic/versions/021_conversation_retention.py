"""An institution's conversation retention period (#113, SEC-132, Spec 05 section 6.1).

Masked conversations are deleted 90 days after they start; an institution may shorten that.
`institutions.conversation_retention_days` (1..90, default 90) sets `expires_at` for new
conversations. Shortening it also brings existing conversations forward: the app role has no
UPDATE on `conversations.expires_at`, so `cap_conversation_retention()` does it. It takes no
argument: it reads the stored period of the caller's own tenant (`app.institution_id`), so it can
only apply what an owner saved, never a shorter value of its own; and it only ever lowers an
expiry. It runs as the schema owner, which RLS also binds (FORCE): two owner policies, limited to
the current tenant, let it read and update those rows and nothing else.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "021"
down_revision = "020"
branch_labels = None
depends_on = None

UPGRADE = r"""
ALTER TABLE institutions ADD COLUMN IF NOT EXISTS conversation_retention_days smallint NOT NULL DEFAULT 90;
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_conversation_retention_days;
ALTER TABLE institutions ADD CONSTRAINT ck_institutions_conversation_retention_days
    CHECK (conversation_retention_days BETWEEN 1 AND 90);

DROP POLICY IF EXISTS conversations_owner_retention_read ON conversations;
CREATE POLICY conversations_owner_retention_read ON conversations FOR SELECT TO justbot_owner
    USING (institution_id = app_current_institution());
DROP POLICY IF EXISTS conversations_owner_retention_cap ON conversations;
CREATE POLICY conversations_owner_retention_cap ON conversations FOR UPDATE TO justbot_owner
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());

CREATE OR REPLACE FUNCTION cap_conversation_retention() RETURNS integer
LANGUAGE sql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    WITH period AS (
        SELECT conversation_retention_days AS days
          FROM public.institutions
         WHERE id = public.app_current_institution()
           AND conversation_retention_days BETWEEN 1 AND 90
    ), capped AS (
        UPDATE public.conversations c
           SET expires_at = c.started_at + make_interval(days => period.days)
          FROM period
         WHERE c.institution_id = public.app_current_institution()
           AND c.expires_at > c.started_at + make_interval(days => period.days)
        RETURNING 1
    )
    SELECT count(*)::integer FROM capped
$$;
REVOKE ALL ON FUNCTION cap_conversation_retention() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cap_conversation_retention() TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS cap_conversation_retention();
DROP POLICY IF EXISTS conversations_owner_retention_cap ON conversations;
DROP POLICY IF EXISTS conversations_owner_retention_read ON conversations;
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_conversation_retention_days;
ALTER TABLE institutions DROP COLUMN IF EXISTS conversation_retention_days;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
