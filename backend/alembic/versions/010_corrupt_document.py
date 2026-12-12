"""Job error code `corrupt_document` (Spec 02 §12, ING-020).

A file that passed the byte sniff but that the parser cannot open (a damaged
PDF) now fails with its own code instead of `unsupported_type`, so the panel
can say what is wrong. Downgrade turns such jobs into `internal`.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "010"
down_revision = "009"
branch_labels = None
depends_on = None

UPGRADE = r"""
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_error_code;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_error_code CHECK (error_code IS NULL OR error_code IN (
    'unsupported_type', 'too_large', 'too_many_pages', 'archive_bomb', 'encrypted_pdf', 'parse_timeout',
    'ocr_failed', 'empty_document', 'corrupt_document', 'injection_flagged', 'embedding_quota', 'internal'));
"""

# jobs has FORCE ROW LEVEL SECURITY, which binds the owner too: without lifting it for this one
# statement the UPDATE would see no rows. The migration runs in one transaction, so no other
# session ever sees the table without FORCE.
DOWNGRADE = r"""
ALTER TABLE jobs NO FORCE ROW LEVEL SECURITY;
UPDATE jobs SET error_code = 'internal' WHERE error_code = 'corrupt_document';
ALTER TABLE jobs FORCE ROW LEVEL SECURITY;
ALTER TABLE jobs DROP CONSTRAINT IF EXISTS ck_jobs_error_code;
ALTER TABLE jobs ADD CONSTRAINT ck_jobs_error_code CHECK (error_code IS NULL OR error_code IN (
    'unsupported_type', 'too_large', 'too_many_pages', 'archive_bomb', 'encrypted_pdf', 'parse_timeout',
    'ocr_failed', 'empty_document', 'injection_flagged', 'embedding_quota', 'internal'));
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
