"""Each document version keeps the filename it was uploaded under (ING-025).

A new version may come with a new name (`yonetmelik-2026.pdf`). The document's
`original_filename`, which the panel shows and the download uses, switches to
it when that version becomes current. NULL for notes and for versions stored
before this revision. The app role may now update the document's name.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "012"
down_revision = "011"
branch_labels = None
depends_on = None

UPGRADE = r"""
ALTER TABLE document_versions ADD COLUMN IF NOT EXISTS original_filename varchar(255);
-- The version's own name is written once (INSERT); the document's switches at indexing.
GRANT UPDATE (original_filename) ON documents TO justbot_app;
"""

DOWNGRADE = r"""
REVOKE UPDATE (original_filename) ON documents FROM justbot_app;
ALTER TABLE document_versions DROP COLUMN IF EXISTS original_filename;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
