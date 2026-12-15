"""An answer cut short is stored as such (#95).

The chat endpoint stores every answer it started, also one the client left, the 60-second limit
cut or an outage stopped: its trace keeps the tokens billed and the conversation its activity.
Such a row carries the refusal reason `interrupted`, so the conversation memory skips it like a
refusal of the guards (a half answer is no turn to build on).
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "018"
down_revision = "017"
branch_labels = None
depends_on = None

_OLD = "'low_relevance', 'model_no_answer', 'grounding_failed', 'out_of_scope', 'input_guard', 'output_guard', 'search_only'"

UPGRADE = rf"""
ALTER TABLE messages DROP CONSTRAINT IF EXISTS ck_messages_refusal;
ALTER TABLE messages ADD CONSTRAINT ck_messages_refusal CHECK (
    refusal_reason IS NULL OR (role = 'assistant' AND refusal_reason IN ({_OLD}, 'interrupted')));
"""

# Rows already stored as `interrupted` stay (the migration role cannot rewrite them through
# row-level security): the narrower check is added NOT VALID, so it binds new rows only.
DOWNGRADE = rf"""
ALTER TABLE messages DROP CONSTRAINT IF EXISTS ck_messages_refusal;
ALTER TABLE messages ADD CONSTRAINT ck_messages_refusal CHECK (
    refusal_reason IS NULL OR (role = 'assistant' AND refusal_reason IN ({_OLD}))) NOT VALID;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
