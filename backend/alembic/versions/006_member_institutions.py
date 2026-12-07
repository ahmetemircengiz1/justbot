"""Members read the institutions they belong to (SEC-002, issue #18).

The panel lists a user's institutions and resolves the one in the request
path before a tenant is chosen. Same pattern as `memberships_self_read`:
only in sessions without a tenant, so it never widens a tenant session; the
subquery sees only the caller's own memberships (that policy applies).
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "006"
down_revision = "005"
branch_labels = None
depends_on = None

UPGRADE = r"""
DROP POLICY IF EXISTS institutions_member_read ON institutions;
CREATE POLICY institutions_member_read ON institutions FOR SELECT TO justbot_app
    USING (
        app_current_institution() IS NULL
        AND id IN (SELECT m.institution_id FROM memberships m WHERE m.user_id = app_current_user())
    );
"""

DOWNGRADE = r"""
DROP POLICY IF EXISTS institutions_member_read ON institutions;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
