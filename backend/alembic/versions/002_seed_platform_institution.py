"""Data: the platform tenant that owns the shared regulation corpus (ARC-024).

Revision ID: 002
Revises: 001
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "002"
down_revision = "001"
branch_labels = None
depends_on = None

# Must equal app.ids.PLATFORM_INSTITUTION_ID (locked by tests/test_db_migrations.py).
UPGRADE = r"""
SELECT set_config('app.institution_id', '00000000-0000-7000-8000-000000000001', true);
INSERT INTO institutions (id, public_id, name, slug, status, plan)
VALUES ('00000000-0000-7000-8000-000000000001', 'inst_platform', 'justbot platform', 'platform', 'active', 'platform')
ON CONFLICT (id) DO NOTHING;
"""

DOWNGRADE = r"""
SELECT set_config('app.institution_id', '00000000-0000-7000-8000-000000000001', true);
DELETE FROM institutions WHERE id = '00000000-0000-7000-8000-000000000001'
    AND NOT EXISTS (SELECT 1 FROM audit_log WHERE institution_id = '00000000-0000-7000-8000-000000000001');
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
