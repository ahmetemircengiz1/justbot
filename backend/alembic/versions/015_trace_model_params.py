"""Model parameters in the query trace (RAG-093).

`query_traces.model_params` keeps the generation parameters of the answer (temperature,
max_output_tokens, thinking level) beside `model_id` and `prompt_version`, so an answer can be
reproduced and calibration runs compared. Only numbers and level names: never question or
answer text (SEC-031).
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "015"
down_revision = "014"
branch_labels = None
depends_on = None

UPGRADE = r"""
ALTER TABLE query_traces ADD COLUMN IF NOT EXISTS model_params jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE query_traces DROP CONSTRAINT IF EXISTS ck_query_traces_model_params;
ALTER TABLE query_traces ADD CONSTRAINT ck_query_traces_model_params
    CHECK (jsonb_typeof(model_params) = 'object' AND pg_column_size(model_params) <= 2048);
"""

DOWNGRADE = r"""
ALTER TABLE query_traces DROP CONSTRAINT IF EXISTS ck_query_traces_model_params;
ALTER TABLE query_traces DROP COLUMN IF EXISTS model_params;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
