"""Owner's manual publish and pause of a bot, with a reason (#107, Spec 05 section 6.1).

Until the publish gate (M8, Spec 06 section 7) measures a bot, an owner publishes or pauses it by
hand and says why. The reason is the owner's own text, so it cannot go into the audit metadata
(no user text there); `bot_status_changes` keeps each change with its reason, the content version
it published and who made it. The audit chain records the event itself (`bot.published`,
`bot.paused`). Rows are only ever added: the app role inserts and reads, never updates.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "020"
down_revision = "019"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS bot_status_changes (
    id uuid NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    status varchar(16) NOT NULL,
    reason text NOT NULL,
    content_version integer NOT NULL,
    actor_id varchar(40) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_bot_status_changes PRIMARY KEY (id),
    CONSTRAINT fk_bot_status_changes_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_bot_status_changes_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT ck_bot_status_changes_status CHECK (status IN ('published', 'paused')),
    CONSTRAINT ck_bot_status_changes_reason CHECK (char_length(reason) BETWEEN 10 AND 500)
);
CREATE INDEX IF NOT EXISTS ix_bot_status_changes_bot_id_created_at ON bot_status_changes (bot_id, created_at);

ALTER TABLE bot_status_changes ENABLE ROW LEVEL SECURITY;
ALTER TABLE bot_status_changes FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS bot_status_changes_tenant ON bot_status_changes;
CREATE POLICY bot_status_changes_tenant ON bot_status_changes FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS bot_status_changes_maint ON bot_status_changes;
CREATE POLICY bot_status_changes_maint ON bot_status_changes FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

REVOKE ALL ON bot_status_changes FROM PUBLIC;
GRANT SELECT, INSERT ON bot_status_changes TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON bot_status_changes TO justbot_maint;
"""

DOWNGRADE = r"""
DROP TABLE IF EXISTS bot_status_changes;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
