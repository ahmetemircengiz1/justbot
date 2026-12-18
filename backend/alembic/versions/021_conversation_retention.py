"""An institution's conversation retention period (#113, SEC-132, Spec 05 section 6.1).

Masked conversations are deleted 90 days after they start; an institution may shorten that.
`institutions.conversation_retention_days` (1..90, default 90) sets `expires_at` for new
conversations. Shortening it also brings existing conversations forward: the app role has no
UPDATE on `conversations.expires_at`, so `cap_conversation_retention` does it. It only ever lowers
an expiry, only within the caller's own tenant (`app.institution_id`), and only for 1..90 days.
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

CREATE OR REPLACE FUNCTION cap_conversation_retention(p_days integer) RETURNS integer
LANGUAGE sql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    WITH capped AS (
        UPDATE public.conversations
           SET expires_at = started_at + make_interval(days => p_days)
         WHERE institution_id = public.app_current_institution()
           AND p_days BETWEEN 1 AND 90
           AND expires_at > started_at + make_interval(days => p_days)
        RETURNING 1
    )
    SELECT count(*)::integer FROM capped
$$;
REVOKE ALL ON FUNCTION cap_conversation_retention(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION cap_conversation_retention(integer) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS cap_conversation_retention(integer);
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_conversation_retention_days;
ALTER TABLE institutions DROP COLUMN IF EXISTS conversation_retention_days;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
