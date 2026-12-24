"""Conflicts between passages of a bot (#154, ING-060, ING-061; Spec 01 section 5).

A row names two chunks (the smaller id first), what they disagree on and the two values. It goes
with either chunk. Finding one never blocks search; an editor resolves or dismisses it.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "028"
down_revision = "027"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS conflicts (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    chunk_a uuid NOT NULL,
    chunk_b uuid NOT NULL,
    kind varchar(16) NOT NULL,
    topic varchar(32) NOT NULL,
    value_a varchar(64) NOT NULL,
    value_b varchar(64) NOT NULL,
    status varchar(16) NOT NULL DEFAULT 'open',
    detected_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    resolved_by uuid,
    CONSTRAINT pk_conflicts PRIMARY KEY (id),
    CONSTRAINT uq_conflicts_public_id UNIQUE (public_id),
    CONSTRAINT uq_conflicts_pair UNIQUE (chunk_a, chunk_b, kind, topic),
    CONSTRAINT fk_conflicts_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_conflicts_bot FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    -- chunks has no (id, institution_id) key; rows are written only from chunks the writer's own
    -- tenant session found, and RLS checks institution_id on the way in.
    CONSTRAINT fk_conflicts_chunk_a FOREIGN KEY (chunk_a) REFERENCES chunks (id) ON DELETE CASCADE,
    CONSTRAINT fk_conflicts_chunk_b FOREIGN KEY (chunk_b) REFERENCES chunks (id) ON DELETE CASCADE,
    CONSTRAINT fk_conflicts_resolved_by_users FOREIGN KEY (resolved_by) REFERENCES users (id) ON DELETE SET NULL,
    CONSTRAINT ck_conflicts_public_id CHECK (public_id ~ '^cfl_[0-9A-Za-z]{22}$'),
    CONSTRAINT ck_conflicts_order CHECK (chunk_a < chunk_b),
    CONSTRAINT ck_conflicts_kind CHECK (kind IN ('date', 'amount', 'percent', 'duration', 'count')),
    CONSTRAINT ck_conflicts_status CHECK (status IN ('open', 'resolved', 'dismissed')),
    CONSTRAINT ck_conflicts_resolved CHECK ((status = 'open') = (resolved_at IS NULL))
);
CREATE INDEX IF NOT EXISTS ix_conflicts_bot_id_status ON conflicts (bot_id, status);
CREATE INDEX IF NOT EXISTS ix_conflicts_chunk_b ON conflicts (chunk_b);

ALTER TABLE conflicts ENABLE ROW LEVEL SECURITY;
ALTER TABLE conflicts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS conflicts_tenant ON conflicts;
CREATE POLICY conflicts_tenant ON conflicts FOR ALL TO justbot_app
    USING (institution_id = app_current_institution()) WITH CHECK (institution_id = app_current_institution());
DROP POLICY IF EXISTS conflicts_maint ON conflicts;
CREATE POLICY conflicts_maint ON conflicts FOR ALL TO justbot_maint USING (true) WITH CHECK (true);
REVOKE ALL ON conflicts FROM PUBLIC;
GRANT SELECT, INSERT ON conflicts TO justbot_app;
GRANT UPDATE (status, resolved_at, resolved_by) ON conflicts TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON conflicts TO justbot_maint;
"""

DOWNGRADE = r"""
DROP TABLE IF EXISTS conflicts;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
