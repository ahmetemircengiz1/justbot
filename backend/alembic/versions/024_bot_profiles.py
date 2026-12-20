"""Bot profile vectors (#145, RAG-110; decision record 2026-12-20-coklu-bot-yonlendirme).

`bots.profile_embedding` (008) was never filled. `profile_version` is the content version the
profile was built from (NULL: never, or the description or sample questions changed since), and
`profile_model` the embedding model's label: vectors of different models are never compared
(ING-052), so a bot whose profile is another model's is behind too. A worker loop rebuilds what
is behind; the definer function names those bots (ids, nothing else), as `stale_vocabularies`
does. Its policy shows the owner role every bot's row: a policy cannot know the current model.
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "024"
down_revision = "023"
branch_labels = None
depends_on = None

UPGRADE = r"""
ALTER TABLE bots ADD COLUMN IF NOT EXISTS profile_version integer;
ALTER TABLE bots ADD COLUMN IF NOT EXISTS profile_model varchar(80);
-- A vector without a label cannot be compared with anything: cleared, the worker builds it again.
-- FORCE row level security binds the owner too: lifted for this statement only (as 010 does).
ALTER TABLE bots NO FORCE ROW LEVEL SECURITY;
UPDATE bots SET profile_embedding = NULL WHERE profile_embedding IS NOT NULL AND profile_model IS NULL;
ALTER TABLE bots FORCE ROW LEVEL SECURITY;
ALTER TABLE bots DROP CONSTRAINT IF EXISTS ck_bots_profile;
ALTER TABLE bots ADD CONSTRAINT ck_bots_profile CHECK (profile_embedding IS NULL OR profile_model IS NOT NULL);
GRANT UPDATE (profile_version, profile_model) ON bots TO justbot_app;

-- bots is under FORCE RLS, which binds the owner role too: the definer below only reads them.
DROP POLICY IF EXISTS bots_owner_stale_profile ON bots;
CREATE POLICY bots_owner_stale_profile ON bots FOR SELECT TO justbot_owner
    USING (true);

CREATE OR REPLACE FUNCTION stale_bot_profiles(p_limit integer, p_model text)
RETURNS TABLE (institution_id uuid, bot_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT b.institution_id, b.id
      FROM public.bots b
     WHERE b.profile_version IS DISTINCT FROM b.content_version OR b.profile_model IS DISTINCT FROM p_model
     ORDER BY random() -- bots that cannot be built yet never crowd out the others
     LIMIT least(greatest(p_limit, 0), 1000)
$$;
REVOKE ALL ON FUNCTION stale_bot_profiles(integer, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION stale_bot_profiles(integer, text) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS stale_bot_profiles(integer, text);
DROP POLICY IF EXISTS bots_owner_stale_profile ON bots;
ALTER TABLE bots DROP CONSTRAINT IF EXISTS ck_bots_profile;
-- Without the label columns the vectors are of no known model.
ALTER TABLE bots NO FORCE ROW LEVEL SECURITY;
UPDATE bots SET profile_embedding = NULL WHERE profile_embedding IS NOT NULL;
ALTER TABLE bots FORCE ROW LEVEL SECURITY;
ALTER TABLE bots DROP COLUMN IF EXISTS profile_model;
ALTER TABLE bots DROP COLUMN IF EXISTS profile_version;
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
