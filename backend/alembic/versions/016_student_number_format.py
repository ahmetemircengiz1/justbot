"""An institution's student-number format for masking (SEC-030).

`institutions.student_number_format` is a template, never a regex: `#` is a digit, `A` a letter,
other characters stand for themselves (letters, digits, `-`, `/`, `.`), at most 32 characters
with at least four digit places. The masking service compiles it into a linear pattern; the
check here keeps a malformed value out of the table even if written around the service.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "016"
down_revision = "015"
branch_labels = None
depends_on = None

UPGRADE = r"""
ALTER TABLE institutions ADD COLUMN IF NOT EXISTS student_number_format text;
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_student_number_format;
ALTER TABLE institutions ADD CONSTRAINT ck_institutions_student_number_format
    CHECK (
        student_number_format IS NULL
        OR (
            student_number_format ~ '^[#A-Za-z0-9./-]{1,32}$'
            AND length(student_number_format) - length(replace(student_number_format, '#', '')) >= 4
        )
    );
"""

DOWNGRADE = r"""
ALTER TABLE institutions DROP CONSTRAINT IF EXISTS ck_institutions_student_number_format;
ALTER TABLE institutions DROP COLUMN IF EXISTS student_number_format;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
