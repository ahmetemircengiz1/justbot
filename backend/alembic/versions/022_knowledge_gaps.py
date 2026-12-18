"""Knowledge gaps: clusters of questions the bot could not answer (#114, RAG-141, Spec 01 section 5.4).

An answer that ended in a refusal for want of an answer (`low_relevance`, `model_no_answer`,
`grounding_failed`, `out_of_scope`) or that got a thumbs-down marks its question as a gap. An
hourly worker pass embeds those questions and clusters them per bot: a question joins the open
gap holding a member at least 0.9 cosine-similar to it, or starts a new one.

No question text is copied here. `knowledge_gap_members` points at the answer and at the question
message before it; the panel reads the masked text from `messages`. A member without a gap marks
an answer looked at that cannot be clustered (no question before it, an empty one, one the
provider rejects), so no pass picks it up again. A deleted conversation takes
its members with it (cascade), and a trigger deletes a gap as its last member goes, so a gap
never outlives the conversations it came from (SEC-132). Each member keeps its own question's
embedding (derived from masked text), so nothing of a deleted question stays behind in its gap;
`knowledge_gaps` keeps the embedding model, the status and, once resolved, the note document.

The worker runs without a tenant: `knowledge_gap_backlog()` names the institutions with answers
of live conversations not clustered yet, the most recent first (ids, nothing else); each is then
processed in its own tenant session. The function runs as the schema owner, which FORCE RLS
binds too: four owner read policies let it see exactly the rows it needs (refused answers,
thumbs-down ratings, live conversations, member ids).
"""

from __future__ import annotations

from migration_helpers import execute_script

revision = "022"
down_revision = "021"
branch_labels = None
depends_on = None

UPGRADE = r"""
CREATE TABLE IF NOT EXISTS knowledge_gaps (
    id uuid NOT NULL,
    public_id varchar(40) NOT NULL,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    embedding_model varchar(80) NOT NULL,
    status varchar(10) NOT NULL DEFAULT 'open',
    resolved_document_id uuid,
    resolved_by varchar(40),
    resolved_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_knowledge_gaps PRIMARY KEY (id),
    CONSTRAINT uq_knowledge_gaps_public_id UNIQUE (public_id),
    CONSTRAINT uq_knowledge_gaps_id_institution_id_bot_id UNIQUE (id, institution_id, bot_id),
    CONSTRAINT fk_knowledge_gaps_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_knowledge_gaps_bot_id_institution_id_bots FOREIGN KEY (bot_id, institution_id)
        REFERENCES bots (id, institution_id) ON DELETE CASCADE,
    CONSTRAINT ck_knowledge_gaps_public_id CHECK (public_id ~ '^gap_[0-9A-Za-z]{22}$'),
    CONSTRAINT ck_knowledge_gaps_status CHECK (status IN ('open', 'resolved')),
    CONSTRAINT ck_knowledge_gaps_resolution CHECK (
        (status = 'open' AND resolved_at IS NULL AND resolved_by IS NULL AND resolved_document_id IS NULL)
        OR (status = 'resolved' AND resolved_at IS NOT NULL AND resolved_by IS NOT NULL)
    )
);
CREATE INDEX IF NOT EXISTS ix_knowledge_gaps_bot_id_status ON knowledge_gaps (bot_id, status);

CREATE TABLE IF NOT EXISTS knowledge_gap_members (
    answer_message_id uuid NOT NULL,
    question_message_id uuid,
    gap_id uuid,
    institution_id uuid NOT NULL,
    bot_id uuid NOT NULL,
    embedding vector(768),
    created_at timestamptz NOT NULL,
    CONSTRAINT pk_knowledge_gap_members PRIMARY KEY (answer_message_id),
    CONSTRAINT fk_knowledge_gap_members_institution_id_institutions FOREIGN KEY (institution_id)
        REFERENCES institutions (id) ON DELETE CASCADE,
    CONSTRAINT fk_knowledge_gap_members_answer FOREIGN KEY (answer_message_id, institution_id, bot_id)
        REFERENCES messages (id, institution_id, bot_id) ON DELETE CASCADE,
    CONSTRAINT fk_knowledge_gap_members_question FOREIGN KEY (question_message_id, institution_id, bot_id)
        REFERENCES messages (id, institution_id, bot_id) ON DELETE CASCADE,
    CONSTRAINT fk_knowledge_gap_members_gap FOREIGN KEY (gap_id, institution_id, bot_id)
        REFERENCES knowledge_gaps (id, institution_id, bot_id) ON DELETE CASCADE,
    CONSTRAINT ck_knowledge_gap_members_placed CHECK (
        (gap_id IS NULL AND embedding IS NULL)
        OR (gap_id IS NOT NULL AND embedding IS NOT NULL AND question_message_id IS NOT NULL)
    )
);
CREATE INDEX IF NOT EXISTS ix_knowledge_gap_members_gap_id ON knowledge_gap_members (gap_id);

-- A gap goes with its last member (a deleted conversation, the asker's own deletion). Runs as the
-- deleting role, under its own RLS: the app role in its tenant, or the maintenance role. The gap row
-- is locked first: a clustering pass placing a member holds that lock, and the membership check
-- after it (a new snapshot, READ COMMITTED) then sees the member it committed.
CREATE OR REPLACE FUNCTION knowledge_gap_drop_empty() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp
AS $$
BEGIN
    IF OLD.gap_id IS NULL THEN
        RETURN NULL;
    END IF;
    PERFORM 1 FROM public.knowledge_gaps g WHERE g.id = OLD.gap_id FOR UPDATE;
    IF NOT EXISTS (SELECT 1 FROM public.knowledge_gap_members m WHERE m.gap_id = OLD.gap_id) THEN
        DELETE FROM public.knowledge_gaps g WHERE g.id = OLD.gap_id;
    END IF;
    RETURN NULL;
END
$$;
DROP TRIGGER IF EXISTS knowledge_gap_members_drop_empty ON knowledge_gap_members;
CREATE TRIGGER knowledge_gap_members_drop_empty AFTER DELETE ON knowledge_gap_members
    FOR EACH ROW EXECUTE FUNCTION knowledge_gap_drop_empty();

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['knowledge_gaps', 'knowledge_gap_members'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_tenant', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR ALL TO justbot_app USING (institution_id = app_current_institution())'
                       ' WITH CHECK (institution_id = app_current_institution())', t || '_tenant', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_maint', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR ALL TO justbot_maint USING (true) WITH CHECK (true)', t || '_maint', t);
    END LOOP;
END
$$;

-- Least privilege: a gap only changes its resolution; members are added, never changed (they go
-- by cascade); a gap left without members is deleted.
REVOKE ALL ON knowledge_gaps, knowledge_gap_members FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON knowledge_gaps TO justbot_app;
GRANT UPDATE (status, resolved_document_id, resolved_by, resolved_at) ON knowledge_gaps TO justbot_app;
GRANT SELECT, INSERT ON knowledge_gap_members TO justbot_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON knowledge_gaps, knowledge_gap_members TO justbot_maint;

-- What the backlog function below reads, and nothing more: refused answers, thumbs-down ratings,
-- live conversations and member ids, of every tenant (it returns institution ids only).
DROP POLICY IF EXISTS messages_owner_gap_backlog ON messages;
CREATE POLICY messages_owner_gap_backlog ON messages FOR SELECT TO justbot_owner
    USING (role = 'assistant' AND (
        refusal_reason IN ('low_relevance', 'model_no_answer', 'grounding_failed', 'out_of_scope')
        OR EXISTS (SELECT 1 FROM feedback f WHERE f.message_id = messages.id AND f.rating = 'down')
    ));
DROP POLICY IF EXISTS feedback_owner_gap_backlog ON feedback;
CREATE POLICY feedback_owner_gap_backlog ON feedback FOR SELECT TO justbot_owner USING (rating = 'down');
DROP POLICY IF EXISTS conversations_owner_gap_backlog ON conversations;
CREATE POLICY conversations_owner_gap_backlog ON conversations FOR SELECT TO justbot_owner USING (expires_at > now());
DROP POLICY IF EXISTS knowledge_gap_members_owner_backlog ON knowledge_gap_members;
CREATE POLICY knowledge_gap_members_owner_backlog ON knowledge_gap_members FOR SELECT TO justbot_owner USING (true);

CREATE OR REPLACE FUNCTION knowledge_gap_backlog(p_limit integer)
RETURNS TABLE (institution_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $$
    SELECT pending.institution_id
      FROM (
        SELECT m.institution_id, m.created_at
          FROM public.messages m
          LEFT JOIN public.feedback f ON f.message_id = m.id
         WHERE m.role = 'assistant'
           AND (m.refusal_reason IN ('low_relevance', 'model_no_answer', 'grounding_failed', 'out_of_scope')
                OR f.rating = 'down')
           AND EXISTS (SELECT 1 FROM public.conversations c WHERE c.id = m.conversation_id AND c.expires_at > now())
           AND NOT EXISTS (SELECT 1 FROM public.knowledge_gap_members g WHERE g.answer_message_id = m.id)
           -- Only for the worker's pass, which runs with no tenant: a tenant session (every request)
           -- learns nothing of other institutions from it.
           AND nullif(current_setting('app.institution_id', true), '') IS NULL
      ) pending
     GROUP BY pending.institution_id
     ORDER BY max(pending.created_at) DESC, pending.institution_id
     LIMIT least(greatest(p_limit, 0), 1000)
$$;
REVOKE ALL ON FUNCTION knowledge_gap_backlog(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION knowledge_gap_backlog(integer) TO justbot_app;
"""

DOWNGRADE = r"""
DROP FUNCTION IF EXISTS knowledge_gap_backlog(integer);
DROP POLICY IF EXISTS feedback_owner_gap_backlog ON feedback;
DROP POLICY IF EXISTS messages_owner_gap_backlog ON messages;
DROP POLICY IF EXISTS conversations_owner_gap_backlog ON conversations;
DROP TABLE IF EXISTS knowledge_gap_members;
DROP TABLE IF EXISTS knowledge_gaps;
DROP FUNCTION IF EXISTS knowledge_gap_drop_empty();
"""


def upgrade() -> None:
    execute_script(UPGRADE)


def downgrade() -> None:
    execute_script(DOWNGRADE)
