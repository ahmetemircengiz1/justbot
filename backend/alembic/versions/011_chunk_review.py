"""Content injection flags and the review queue in the database (ING-040, ING-041).

- `flags` holds only the scanner's codes, and a flagged chunk is never left
  unreviewed (`review_status <> 'none'`), so it cannot become active before an
  editor approves it (with `ck_chunks_review_before_active`).
- A trigger keeps the review honest for every role: a chunk stored with
  flags starts `pending` and inactive (a copied approval does not carry over),
  flags are never removed, a reviewed chunk never goes back to `none`, and a
  chunk that gains a flag (a rescan with a newer scanner) goes back to
  `pending` and out of search.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "011"
down_revision = "010"
branch_labels = None
depends_on = None

FLAGS = "'instruction', 'role_tag', 'special_token', 'encoded_instruction', 'hidden_characters', 'repetition'"

UPGRADE = rf"""
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS ck_chunks_flags;
ALTER TABLE chunks ADD CONSTRAINT ck_chunks_flags CHECK (flags <@ ARRAY[{FLAGS}]::text[]);
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS ck_chunks_flagged_reviewed;
ALTER TABLE chunks ADD CONSTRAINT ck_chunks_flagged_reviewed CHECK (cardinality(flags) = 0 OR review_status <> 'none');

CREATE OR REPLACE FUNCTION chunks_check_review()
RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF cardinality(NEW.flags) > 0 AND (NEW.review_status <> 'pending' OR NEW.is_active) THEN
            RAISE EXCEPTION 'a flagged chunk must wait for review' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF NOT (NEW.flags @> OLD.flags) THEN
        RAISE EXCEPTION 'chunk flags cannot be removed' USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.review_status <> 'none' AND NEW.review_status = 'none' THEN
        RAISE EXCEPTION 'a reviewed chunk cannot become unreviewed' USING ERRCODE = 'check_violation';
    END IF;
    IF NOT (OLD.flags @> NEW.flags) AND NEW.review_status <> 'pending' THEN
        RAISE EXCEPTION 'a newly flagged chunk must wait for review' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION chunks_check_review() FROM PUBLIC;
DROP TRIGGER IF EXISTS chunks_review ON chunks;
CREATE TRIGGER chunks_review BEFORE INSERT OR UPDATE OF flags, review_status ON chunks
    FOR EACH ROW EXECUTE FUNCTION chunks_check_review();
"""

DOWNGRADE = r"""
DROP TRIGGER IF EXISTS chunks_review ON chunks;
DROP FUNCTION IF EXISTS chunks_check_review();
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS ck_chunks_flagged_reviewed;
ALTER TABLE chunks DROP CONSTRAINT IF EXISTS ck_chunks_flags;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
