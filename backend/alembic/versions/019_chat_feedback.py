"""Chat feedback and the asker's own deletion (#96, Spec 01 section 5.4, RAG-140).

`feedback` holds one rating per answer: up or down, a reason code only with down, and a short
comment masked before it is stored (ARC-031). The asker may change it (an upsert on the message),
so the app role updates those columns only.

An asker deletes a conversation of their own (Spec 05 section 3): the app role gets DELETE on
`conversations`, and the rows below it (messages, their traces, their feedback) go by cascade.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "019"
down_revision = "018"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS feedback (
    message_id uuid NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    rating varchar(4) NOT NULL,
    reason_code varchar(16),
    comment_masked text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_feedback PRIMARY KEY (message_id),
    CONSTRAINT fk_feedback_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_feedback_message_id_institution_id_messages FOREIGN KEY (message_id, institution_id)
        REFERENCES messages (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT fk_feedback_message_bot FOREIGN KEY (message_id, institution_id, bot_id)
        REFERENCES messages (id, institution_id, bot_id) ON DELETE CASCADE,
    CONSTRAINT ck_feedback_rating CHECK (rating IN ('up', 'down')),
    CONSTRAINT ck_feedback_reason CHECK (
        reason_code IS NULL OR (rating = 'down' AND reason_code IN ('wrong', 'incomplete', 'irrelevant', 'outdated', 'other'))),
    CONSTRAINT ck_feedback_comment CHECK (
        comment_masked IS NULL OR (rating = 'down' AND char_length(comment_masked) <= 500))
);
CREATE INDEX IF NOT EXISTS ix_feedback_bot_id_created_at ON feedback (bot_id, created_at);

ALTER TABLE feedback ENABLE ROW LEVEL SECURITY;
ALTER TABLE feedback FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS feedback_tenant ON feedback;
CREATE POLICY feedback_tenant ON feedback FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS feedback_maint ON feedback;
CREATE POLICY feedback_maint ON feedback FOR ALL TO justbot_maint USING (true) WITH CHECK (true);

REVOKE ALL ON feedback FROM PUBLIC;
GRANT SELECT, INSERT ON feedback TO justbot_app;
GRANT UPDATE (rating, reason_code, comment_masked, updated_at) ON feedback TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON feedback TO justbot_maint;
GRANT DELETE ON conversations TO justbot_app;
"""

DOWNGRADE = r"""
REVOKE DELETE ON conversations FROM justbot_app;
DROP TABLE IF EXISTS feedback;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
