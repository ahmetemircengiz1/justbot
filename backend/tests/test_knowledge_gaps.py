# covers: RAG-141, SEC-002, SEC-030, SEC-031, SEC-049, SEC-063, SEC-132, ARC-031
"""Knowledge gaps (#114): unanswered questions clustered per bot, listed for editors and closed
by writing an institution note. Clustering runs with the app role, so RLS and the backlog
function are exercised for real."""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from datetime import timedelta

import pytest

import asyncio

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.embedding import EMBEDDING_DIM, EmbeddingProvider, EmbeddingTask, Vector, l2_normalize
from app.providers.fakes import FakeEmbedding
from app.services.chat.gaps import PASS_LOCK, GapClusterer
from app.services.content.chunking import count_tokens
from tests.test_conversations import Seeded, conversation, message
from tests.test_members import join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    CSRF,
    assert_problem,
    clock,
    cookies,
    http,
    panel_app,
)
from tests.test_sources import new_bot, store

pytestmark = [pytest.mark.db, pytest.mark.redis]

STUDENT = "20211234"


def axis(i: int) -> list[float]:
    values = [0.0] * EMBEDDING_DIM
    values[i] = 1.0
    return values


def tilted(base: int, other: int, cosine: float) -> Vector:
    """A unit vector at `cosine` to `axis(base)`."""
    values = [0.0] * EMBEDDING_DIM
    values[base] = cosine
    values[other] = math.sqrt(1 - cosine * cosine)
    return l2_normalize(values)


class Scripted(EmbeddingProvider):
    """Vectors chosen per text (others fall back to the fake); records what it was sent."""

    name = "scripted"
    model_id = "fake-embedding-1"

    def __init__(
        self, vectors: dict[str, Vector] | None = None, *, exhausted: bool = False, gate: asyncio.Event | None = None,
        budget_per_call: int | None = None, retired: bool = False, max_call_tokens: int | None = None,
    ) -> None:
        self.max_call_tokens = max_call_tokens
        self.refused_for_size = 0
        self.retired = retired
        self.vectors = vectors or {}
        self.exhausted = exhausted
        self.budget_per_call = budget_per_call
        self.gate = gate
        self.calls = 0
        self.sent: list[str] = []
        self._fake = FakeEmbedding()

    async def embed(self, texts: Sequence[str], task: EmbeddingTask) -> list[Vector]:
        assert task == EmbeddingTask.QUERY
        self.calls += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.max_call_tokens is not None and sum(count_tokens(t) for t in texts) > self.max_call_tokens:
            self.refused_for_size += 1
            raise ProviderError(ProviderErrorKind.BAD_REQUEST, self.name, "request too large")
        too_many = self.budget_per_call is not None and len(texts) > self.budget_per_call
        if self.exhausted or too_many or any("BUDGET" in t for t in texts):
            # As the metered provider reports it (QuotaMeter.reserve turns QuotaExhausted into this).
            raise ProviderError(ProviderErrorKind.QUOTA, self.name, "budget bot")
        if self.retired:
            raise ProviderError(ProviderErrorKind.BAD_REQUEST, self.name, "unknown model")
        if any("BROKEN" in t for t in texts):  # the provider rejects the whole call
            raise ProviderError(ProviderErrorKind.BAD_REQUEST, self.name, "rejected")
        if any("THROTTLED" in t for t in texts):
            raise ProviderError(ProviderErrorKind.RATE_LIMITED, self.name, "slow down")
        self.sent.extend(texts)
        return [self.vectors.get(t) or self._fake.vector(t) for t in texts]


async def bot_row(conn, bot_public: str) -> uuid.UUID:
    return await conn.fetchval("SELECT id FROM bots WHERE public_id = $1", bot_public)


async def exchange(
    conn, iid: uuid.UUID, bot: uuid.UUID, clock, question: str, *, refusal: str | None = "low_relevance",
    rating: str | None = None, left: timedelta = timedelta(days=90), age: timedelta = timedelta(hours=1),
) -> Seeded:
    c = await conversation(conn, iid, bot, clock.now, age=age, left=left)
    await message(conn, iid, bot, c, "user", question)
    await message(conn, iid, bot, c, "assistant", "Bu konuda belgelerde bilgi bulamadım.", refusal=refusal, rating=rating)
    return c


async def gaps(conn, iid: uuid.UUID) -> list[dict]:
    rows = await conn.fetch(
        "SELECT g.public_id, g.status, b.public_id AS bot, count(m.*) AS n FROM knowledge_gaps g"
        " JOIN bots b ON b.id = g.bot_id LEFT JOIN knowledge_gap_members m ON m.gap_id = g.id"
        " WHERE g.institution_id = $1 GROUP BY g.public_id, g.status, b.public_id ORDER BY n DESC, g.public_id",
        iid,
    )
    return [dict(r) for r in rows]


async def editor_setup(panel_app, http, clock, superuser_conn, role: str = "editor"):
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    caller = owner if role == "owner" else await join(panel_app, http, clock, superuser_conn, iid, role)
    bot_public = await new_bot(http, pid, owner)
    return iid, pid, owner, caller, bot_public, await bot_row(superuser_conn, bot_public)


def clusterer(panel_app, clock, embedding: EmbeddingProvider | None = None, **options) -> GapClusterer:
    return GapClusterer(panel_app.state.db, embedding or Scripted(), clock, **options)


# --- clustering -------------------------------------------------------------------------------------


async def test_refused_and_thumbs_down_answers_cluster_and_nothing_else_does(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    for refusal in ("low_relevance", "model_no_answer", "grounding_failed", "out_of_scope"):
        await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?", refusal=refusal)
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?", refusal=None, rating="down")
    # None of these is a gap: guard refusals, search-only replies, interrupted answers, liked or plain answers.
    for refusal in ("input_guard", "output_guard", "search_only", "interrupted"):
        await exchange(superuser_conn, iid, bot, clock, "Kütüphane kaçta açılır?", refusal=refusal)
    await exchange(superuser_conn, iid, bot, clock, "Kütüphane kaçta açılır?", refusal=None, rating="up")
    await exchange(superuser_conn, iid, bot, clock, "Kütüphane kaçta açılır?", refusal=None)
    embedding = Scripted()
    added = await clusterer(panel_app, clock, embedding).cluster(iid)
    assert added == 5
    assert [(g["status"], g["n"]) for g in await gaps(superuser_conn, iid)] == [("open", 5)]
    assert set(embedding.sent) == {"Yaz okulu ücreti ne kadar?"}
    # A second pass finds nothing new: members are kept per answer.
    assert await clusterer(panel_app, clock).cluster(iid) == 0
    assert await superuser_conn.fetchval("SELECT count(*) FROM knowledge_gap_backlog(1000) WHERE institution_id = $1", iid) == 0


async def test_a_question_joins_a_gap_at_cosine_point_nine_and_starts_one_below(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    vectors = {"anchor": l2_normalize(axis(0)), "close": tilted(0, 1, 0.91), "far": tilted(0, 2, 0.89)}
    for question in ("anchor", "close", "far"):
        await exchange(superuser_conn, iid, bot, clock, question)
    assert await clusterer(panel_app, clock, Scripted(vectors)).cluster(iid) == 3
    assert sorted(g["n"] for g in await gaps(superuser_conn, iid)) == [1, 2]


async def test_gaps_never_mix_bots_or_institutions(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    other_bot = await bot_row(superuser_conn, await new_bot(http, pid, owner, "Kütüphane"))
    other_iid, other_pid = await new_institution(superuser_conn)
    other_owner = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    neighbour_bot = await bot_row(superuser_conn, await new_bot(http, other_pid, other_owner))
    for b, i in ((bot, iid), (other_bot, iid), (neighbour_bot, other_iid)):
        await exchange(superuser_conn, i, b, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).run_once()
    mine = await gaps(superuser_conn, iid)
    assert len(mine) == 2 and {g["n"] for g in mine} == {1}
    assert len(await gaps(superuser_conn, other_iid)) == 1


async def test_questions_are_masked_with_the_current_format_before_they_are_embedded(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    # Stored before the institution set its format: the number is still in the row.
    await exchange(superuser_conn, iid, bot, clock, f"Öğrenci no {STUDENT} transkript nerede?")
    await superuser_conn.execute("UPDATE institutions SET student_number_format = '20######' WHERE id = $1", iid)
    embedding = Scripted()
    await clusterer(panel_app, clock, embedding).cluster(iid)
    assert embedding.sent and all(STUDENT not in t for t in embedding.sent)
    assert "[OGRENCI_NO]" in embedding.sent[0]


async def test_an_exhausted_budget_embeds_nothing_and_the_answers_wait(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    assert await clusterer(panel_app, clock, Scripted(exhausted=True)).cluster(iid) == 0
    assert await gaps(superuser_conn, iid) == []
    assert await clusterer(panel_app, clock).cluster(iid) == 1


async def test_expired_conversations_are_not_clustered_and_take_their_gaps_with_them(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    await exchange(superuser_conn, iid, bot, clock, "Eski soru", left=timedelta(minutes=-1))
    kept = await exchange(superuser_conn, iid, bot, clock, "Yeni soru")
    assert await clusterer(panel_app, clock).cluster(iid) == 1
    assert [g["n"] for g in await gaps(superuser_conn, iid)] == [1]
    # The conversation goes (the retention purge, or the asker's own deletion): its members go,
    # and the gap with its last member, at once, with no pass needed.
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", kept.id)
    assert await gaps(superuser_conn, iid) == []


async def test_a_resolved_gap_takes_no_new_questions(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    await superuser_conn.execute(
        "UPDATE knowledge_gaps SET status = 'resolved', resolved_at = now(), resolved_by = 'usr_x' WHERE institution_id = $1", iid
    )
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    assert sorted((g["status"], g["n"]) for g in await gaps(superuser_conn, iid)) == [("open", 1), ("resolved", 1)]


async def test_the_backlog_function_names_institutions_only(superuser_conn) -> None:
    signature = await superuser_conn.fetchrow(
        "SELECT pg_get_function_identity_arguments(oid) AS args, pg_get_function_result(oid) AS result"
        " FROM pg_proc WHERE proname = 'knowledge_gap_backlog'"
    )
    assert signature["args"] == "p_limit integer"
    assert signature["result"] == "TABLE(institution_id uuid)"
    assert await superuser_conn.fetchval("SELECT has_function_privilege('justbot_app', 'knowledge_gap_backlog(integer)', 'EXECUTE')")
    assert not await superuser_conn.fetchval("SELECT has_function_privilege('public', 'knowledge_gap_backlog(integer)', 'EXECUTE')")


# --- the panel --------------------------------------------------------------------------------------


def path(pid: str, rest: str = "") -> str:
    return f"/{pid}/knowledge-gaps{rest}"


@pytest.mark.parametrize("role", ["owner", "editor", "viewer"])
async def test_editors_and_owners_see_and_close_gaps_viewers_do_not(panel_app, http, clock, superuser_conn, role) -> None:
    iid, pid, _, caller, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, role)
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    gap = (await gaps(superuser_conn, iid))[0]["public_id"]
    listed = await req(http, "GET", path(pid), caller)
    resolved = await req(http, "POST", path(pid, f"/{gap}/resolve"), caller, {"title": "Yaz okulu ücreti", "body_markdown": "Ücret 500 TL."})
    if role == "viewer":
        assert_problem(listed, 403)
        assert_problem(resolved, 403)
        assert (await gaps(superuser_conn, iid))[0]["status"] == "open"
    else:
        assert listed.status_code == 200 and [g["id"] for g in listed.json()["items"]] == [gap]
        assert resolved.status_code == 201, resolved.text


async def test_another_institution_is_404_and_no_session_is_401(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, _, editor, _, bot = await editor_setup(panel_app, http, clock, superuser_conn)
    other_iid, other_pid = await new_institution(superuser_conn)
    other_owner = await join(panel_app, http, clock, superuser_conn, other_iid, "owner")
    other_bot = await bot_row(superuser_conn, await new_bot(http, other_pid, other_owner))
    await exchange(superuser_conn, other_iid, other_bot, clock, "Komşu sorusu")
    await clusterer(panel_app, clock).cluster(other_iid)
    theirs = (await gaps(superuser_conn, other_iid))[0]["public_id"]
    assert_problem(await req(http, "GET", path(other_pid), editor), 404)
    # Their gap through my institution: not mine, so not found, and nothing written.
    response = await req(http, "POST", path(pid, f"/{theirs}/resolve"), editor, {"title": "x", "body_markdown": "y"})
    assert_problem(response, 404)
    assert (await gaps(superuser_conn, other_iid))[0]["status"] == "open"
    for bad in ("gap_x", "not-a-gap", "bot_" + "A" * 22):
        assert_problem(await req(http, "POST", path(pid, f"/{bad}/resolve"), editor, {"title": "x", "body_markdown": "y"}), 404)
    http.cookies.clear()
    assert_problem(await http.get(f"/admin/api/institutions/{pid}/knowledge-gaps"), 401)


async def test_the_list_is_masked_counted_ordered_and_filtered(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, editor, bot_public, bot = await editor_setup(panel_app, http, clock, superuser_conn)
    other_public = await new_bot(http, pid, owner, "Kütüphane")
    other_bot = await bot_row(superuser_conn, other_public)
    for _ in range(4):
        last = await exchange(superuser_conn, iid, bot, clock, f"Öğrenci no {STUDENT} transkript nerede?")
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?", age=timedelta(minutes=5))
    await exchange(superuser_conn, iid, other_bot, clock, "Kitap iadesi?")
    await clusterer(panel_app, clock).cluster(iid)
    # Expired after it was clustered (not purged yet): no longer counted or shown.
    await superuser_conn.execute("UPDATE conversations SET expires_at = $2 WHERE id = $1", last.id, clock.now - timedelta(seconds=1))
    await superuser_conn.execute("UPDATE institutions SET student_number_format = '20######' WHERE id = $1", iid)
    items = (await req(http, "GET", path(pid), editor)).json()["items"]
    assert [i["count"] for i in items] == [3, 1, 1]
    top = items[0]
    assert top["bot_id"] == bot_public and top["status"] == "open"
    # Masked again on the way out (the row predates the format); repeats are listed once.
    assert top["questions"] == ["Öğrenci no [OGRENCI_NO] transkript nerede?"]
    assert top["first_seen_at"] <= top["last_seen_at"]
    assert all(i["resolved_at"] is None and i["note_document_id"] is None for i in items)
    only = (await req(http, "GET", path(pid, f"?bot_id={other_public}"), editor)).json()["items"]
    assert [i["questions"] for i in only] == [["Kitap iadesi?"]]
    assert (await req(http, "GET", path(pid, "?status=resolved"), editor)).json()["items"] == []
    assert_problem(await req(http, "GET", path(pid, "?status=all"), editor), 422)
    assert_problem(await req(http, "GET", path(pid, "?bot_id=not-a-bot"), editor), 400)
    assert len((await req(http, "GET", path(pid, "?limit=1"), editor)).json()["items"]) == 1


async def test_resolving_writes_a_note_closes_the_gap_and_is_audited(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, _, editor, bot_public, bot = await editor_setup(panel_app, http, clock, superuser_conn)
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    gap = (await gaps(superuser_conn, iid))[0]["public_id"]
    objects = len(store(panel_app))
    response = await req(
        http, "POST", path(pid, f"/{gap}/resolve"), editor,
        {"title": "Yaz okulu ücreti", "body_markdown": "Yaz okulu ücreti ders başına **500 TL**'dir."},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["gap_id"] == gap and set(body) == {"gap_id", "note"}
    assert body["note"]["kind"] == "note" and body["note"]["title"] == "Yaz okulu ücreti"
    document = body["note"]["document"]["id"]
    assert len(store(panel_app)) == objects + 1
    assert await superuser_conn.fetchval("SELECT b.public_id FROM documents d JOIN bots b ON b.id = d.bot_id WHERE d.public_id = $1", document) == bot_public
    resolved = (await req(http, "GET", path(pid, "?status=resolved"), editor)).json()["items"]
    assert [(i["id"], i["note_document_id"], i["note_title"], i["resolved_by"]) for i in resolved] == [
        (gap, document, "Yaz okulu ücreti", editor.public_id)
    ]
    assert (await req(http, "GET", path(pid), editor)).json()["items"] == []
    audit = await superuser_conn.fetchrow(
        "SELECT actor_id, target, metadata FROM audit_log WHERE institution_id = $1 AND action = 'knowledge_gap.resolved'", iid
    )
    assert audit["actor_id"] == editor.public_id and audit["target"] == gap
    assert "Yaz okulu" not in audit["metadata"]  # ids only, no text
    again = await req(http, "POST", path(pid, f"/{gap}/resolve"), editor, {"title": "x", "body_markdown": "y"})
    assert_problem(again, 409)
    assert again.json()["code"] == "gap_resolved"
    assert len(store(panel_app)) == objects + 1


async def test_a_note_the_sources_refuse_leaves_the_gap_open(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, _, editor, _, bot = await editor_setup(panel_app, http, clock, superuser_conn)
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    gap = (await gaps(superuser_conn, iid))[0]["public_id"]
    for body in ({"title": "", "body_markdown": "y"}, {"title": "x"}, {"title": "x", "body_markdown": "y", "pinned": True},
                 {"title": "x" * 301, "body_markdown": "y"}):
        assert_problem(await req(http, "POST", path(pid, f"/{gap}/resolve"), editor, body), 422)
    # Raw HTML is refused by the note checks themselves.
    refused = await req(http, "POST", path(pid, f"/{gap}/resolve"), editor, {"title": "x", "body_markdown": "<script>alert(1)</script>"})
    assert refused.status_code in (400, 422), refused.text
    assert (await gaps(superuser_conn, iid))[0]["status"] == "open"
    assert await superuser_conn.fetchval("SELECT count(*) FROM audit_log WHERE institution_id = $1 AND action = 'knowledge_gap.resolved'", iid) == 0


async def test_a_gap_keeps_living_while_one_of_its_conversations_does(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    first = await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", first.id)
    assert [g["n"] for g in await gaps(superuser_conn, iid)] == [1]


async def test_a_bot_out_of_budget_does_not_hold_back_the_others(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, owner, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    other_bot = await bot_row(superuser_conn, await new_bot(http, pid, owner, "Kütüphane"))
    for _ in range(3):
        await exchange(superuser_conn, iid, bot, clock, "BUDGET yaz okulu?")
    await exchange(superuser_conn, iid, other_bot, clock, "Kitap iadesi?")
    assert await clusterer(panel_app, clock, batch=2).cluster(iid) == 1
    assert [g["bot"] for g in await gaps(superuser_conn, iid)] == [await superuser_conn.fetchval("SELECT public_id FROM bots WHERE id = $1", other_bot)]


async def test_old_answers_that_cannot_be_embedded_never_hold_back_newer_ones(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    for _ in range(2):
        await exchange(superuser_conn, iid, bot, clock, "BROKEN soru", age=timedelta(days=3))
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?", age=timedelta(minutes=1))
    assert await clusterer(panel_app, clock, batch=1).cluster(iid) == 1
    assert [g["n"] for g in await gaps(superuser_conn, iid)] == [1]


async def test_one_worker_runs_a_pass_and_the_others_skip_it(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?")
    await redis_client.delete(PASS_LOCK)  # Redis outlives a test run; start from no pass
    gate = asyncio.Event()
    busy, idle = Scripted(gate=gate), Scripted()
    running = asyncio.create_task(clusterer(panel_app, clock, busy, redis=redis_client).run_once())
    for _ in range(200):
        if busy.calls:
            break
        await asyncio.sleep(0.01)
    assert busy.calls == 1
    # Another worker while the pass runs: it embeds (and books) nothing.
    assert await clusterer(panel_app, clock, idle, redis=redis_client).run_once() == 0
    assert idle.calls == 0
    gate.set()
    await running
    assert [g["n"] for g in await gaps(superuser_conn, iid)] == [1]
    assert await redis_client.get(PASS_LOCK) is None  # released for the next hour


async def test_the_backlog_skips_expired_conversations_and_lists_the_most_recent_first(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    newer_iid, newer_pid = await new_institution(superuser_conn)
    newer_owner = await join(panel_app, http, clock, superuser_conn, newer_iid, "owner")
    newer_bot = await bot_row(superuser_conn, await new_bot(http, newer_pid, newer_owner))
    expired_iid, expired_pid = await new_institution(superuser_conn)
    expired_owner = await join(panel_app, http, clock, superuser_conn, expired_iid, "owner")
    expired_bot = await bot_row(superuser_conn, await new_bot(http, expired_pid, expired_owner))
    await exchange(superuser_conn, iid, bot, clock, "Eski", age=timedelta(days=2))
    await exchange(superuser_conn, newer_iid, newer_bot, clock, "Yeni", age=timedelta(minutes=1))
    await exchange(superuser_conn, expired_iid, expired_bot, clock, "Süresi dolmuş", age=timedelta(days=3), left=timedelta(days=-1))
    listed = [r["institution_id"] for r in await superuser_conn.fetch("SELECT institution_id FROM knowledge_gap_backlog(1000)")]
    assert expired_iid not in listed
    assert listed.index(newer_iid) < listed.index(iid)
    # A thumbs-down answer the bot did not refuse counts too.
    await exchange(superuser_conn, expired_iid, expired_bot, clock, "Beğenilmedi", refusal=None, rating="down", age=timedelta(minutes=2))
    assert expired_iid in [r["institution_id"] for r in await superuser_conn.fetch("SELECT institution_id FROM knowledge_gap_backlog(1000)")]


async def test_two_editors_closing_one_gap_write_one_note(panel_app, http, clock, superuser_conn, monkeypatch) -> None:
    iid, pid, owner, editor, _, bot = await editor_setup(panel_app, http, clock, superuser_conn)
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    gap = (await gaps(superuser_conn, iid))[0]["public_id"]
    sources = panel_app.state.sources
    real = sources.create_note
    second: list = []
    nested: list = []

    async def while_writing(*args, **kwargs):
        # The other editor clicks while this note is being written (once: theirs runs straight).
        if nested:
            return await real(*args, **kwargs)
        nested.append(True)
        second.append(await req(http, "POST", path(pid, f"/{gap}/resolve"), owner, {"title": "İkinci", "body_markdown": "İkinci not."}))
        return await real(*args, **kwargs)

    monkeypatch.setattr(sources, "create_note", while_writing)
    first = await req(http, "POST", path(pid, f"/{gap}/resolve"), editor, {"title": "Birinci", "body_markdown": "Birinci not."})
    # The note that commits first closes the gap; the other is rolled back with its 409.
    assert second[0].status_code == 201, second[0].text
    assert_problem(first, 409)
    assert first.json()["code"] == "gap_resolved"
    notes = await superuser_conn.fetchval("SELECT count(*) FROM documents WHERE institution_id = $1 AND content_type = 'note'", iid)
    assert notes == 1


async def test_a_question_the_provider_rejects_holds_back_only_itself(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?", age=timedelta(minutes=3))
    await exchange(superuser_conn, iid, bot, clock, "BROKEN soru", age=timedelta(minutes=2))
    await exchange(superuser_conn, iid, bot, clock, "Kayıt yenileme ne zaman?", age=timedelta(minutes=1))
    assert await clusterer(panel_app, clock).cluster(iid) == 2
    assert sorted(g["n"] for g in await gaps(superuser_conn, iid)) == [1, 1]


async def test_a_budget_too_small_for_the_batch_still_takes_questions_one_by_one(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    for question in ("Yaz okulu ücreti?", "Kayıt yenileme ne zaman?", "Burs başvurusu?"):
        await exchange(superuser_conn, iid, bot, clock, question)
    assert await clusterer(panel_app, clock, Scripted(budget_per_call=1)).cluster(iid) == 3


async def test_a_resolve_cut_off_after_the_note_keeps_the_gap_closed(panel_app, http, clock, superuser_conn, monkeypatch) -> None:
    """The note may already be written: reopening the gap would let a retry write a second one."""
    iid, pid, _, editor, _, bot = await editor_setup(panel_app, http, clock, superuser_conn)
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    gap = (await gaps(superuser_conn, iid))[0]["public_id"]
    sources = panel_app.state.sources
    real = sources.create_note

    async def written_then_cut(*args, **kwargs):
        await real(*args, **kwargs)
        raise RuntimeError("the worker went away")

    monkeypatch.setattr(sources, "create_note", written_then_cut)
    try:
        response = await req(http, "POST", path(pid, f"/{gap}/resolve"), editor, {"title": "Birinci", "body_markdown": "Birinci not."})
        assert response.status_code == 500
    except RuntimeError:
        pass  # the transport re-raised it
    monkeypatch.setattr(sources, "create_note", real)
    assert (await gaps(superuser_conn, iid))[0]["status"] == "resolved"
    again = await req(http, "POST", path(pid, f"/{gap}/resolve"), editor, {"title": "İkinci", "body_markdown": "İkinci not."})
    assert_problem(again, 409)
    assert await superuser_conn.fetchval("SELECT count(*) FROM documents WHERE institution_id = $1 AND content_type = 'note'", iid) == 1


async def marked(conn, iid: uuid.UUID) -> int:
    return await conn.fetchval("SELECT count(*) FROM knowledge_gap_members WHERE institution_id = $1 AND gap_id IS NULL", iid)


async def test_answers_that_can_never_be_clustered_are_marked_and_not_taken_up_again(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?")  # proves the provider works
    await exchange(superuser_conn, iid, bot, clock, "BROKEN soru")
    await exchange(superuser_conn, iid, bot, clock, "   ")
    lone = await conversation(superuser_conn, iid, bot, clock.now)  # a refusal with no question before it
    await message(superuser_conn, iid, bot, lone, "assistant", "Bilgi bulamadım.", refusal="low_relevance")
    embedding = Scripted()
    assert await clusterer(panel_app, clock, embedding).cluster(iid) == 1
    assert await marked(superuser_conn, iid) == 3
    assert [g["n"] for g in await gaps(superuser_conn, iid)] == [1]
    assert "   " not in embedding.sent
    assert await superuser_conn.fetchval("SELECT count(*) FROM knowledge_gap_backlog(1000) WHERE institution_id = $1", iid) == 0
    again = Scripted()
    assert await clusterer(panel_app, clock, again).cluster(iid) == 0
    assert again.calls == 0


async def test_a_throttled_provider_gets_no_burst_and_the_answers_wait(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    for n in range(5):
        await exchange(superuser_conn, iid, bot, clock, f"THROTTLED soru {n}")
    embedding = Scripted()
    assert await clusterer(panel_app, clock, embedding).cluster(iid) == 0
    assert embedding.calls == 1
    assert await marked(superuser_conn, iid) == 0  # not given up: tried again next pass
    assert await superuser_conn.fetchval("SELECT count(*) FROM knowledge_gap_backlog(1000) WHERE institution_id = $1", iid) == 1


async def test_a_conversation_deleted_mid_pass_loses_only_its_own_answer(panel_app, http, clock, superuser_conn, monkeypatch) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    gone = await exchange(superuser_conn, iid, bot, clock, "Silinecek soru", age=timedelta(minutes=3))
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?", age=timedelta(minutes=2))
    await exchange(superuser_conn, iid, bot, clock, "Kayıt yenileme?", age=timedelta(minutes=1))
    worker = clusterer(panel_app, clock)
    real = worker._embed

    async def then_deleted(*args, **kwargs):
        result = await real(*args, **kwargs)
        await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", gone.id)  # the asker deletes it
        return result

    monkeypatch.setattr(worker, "_embed", then_deleted)
    assert await worker.cluster(iid) == 2
    assert sorted(g["n"] for g in await gaps(superuser_conn, iid)) == [1, 1]


async def test_a_resolve_failing_before_the_note_gives_the_gap_back(panel_app, http, clock, superuser_conn, monkeypatch) -> None:
    """Redis or storage down before anything was written: the gap is open again and can be closed."""
    iid, pid, _, editor, _, bot = await editor_setup(panel_app, http, clock, superuser_conn)
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    gap = (await gaps(superuser_conn, iid))[0]["public_id"]
    sources = panel_app.state.sources
    real = sources.create_note

    async def redis_down(*args, **kwargs):
        raise ConnectionError("redis went away")

    monkeypatch.setattr(sources, "create_note", redis_down)
    try:
        response = await req(http, "POST", path(pid, f"/{gap}/resolve"), editor, {"title": "Birinci", "body_markdown": "Birinci not."})
        assert response.status_code >= 500
    except ConnectionError:
        pass
    monkeypatch.setattr(sources, "create_note", real)
    assert (await gaps(superuser_conn, iid))[0]["status"] == "open"
    again = await req(http, "POST", path(pid, f"/{gap}/resolve"), editor, {"title": "İkinci", "body_markdown": "İkinci not."})
    assert again.status_code == 201, again.text


async def test_no_other_definer_function_reads_messages(superuser_conn) -> None:
    """The owner may read refused answers of every tenant for the backlog: nothing else may use that."""
    readers = await superuser_conn.fetch(
        "SELECT proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
        " WHERE n.nspname = 'public' AND p.prosecdef AND p.prosrc ~* '\\mmessages\\M'"
    )
    assert [r["proname"] for r in readers] == ["knowledge_gap_backlog"]


def at_angle(degrees: float) -> Vector:
    """A unit vector in the plane of axes 0 and 1."""
    r = math.radians(degrees)
    values = [0.0] * EMBEDDING_DIM
    values[0], values[1] = math.cos(r), math.sin(r)
    return l2_normalize(values)


async def test_a_deleted_first_question_leaves_nothing_behind_in_its_gap(panel_app, http, clock, superuser_conn) -> None:
    """The gap holds no embedding of its own: the one that opened it goes with its conversation,
    and a new question is matched against the members that remain."""
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    vectors = {"ilk": at_angle(0), "ikinci": at_angle(24), "üçüncü": at_angle(46)}
    first = await exchange(superuser_conn, iid, bot, clock, "ilk", age=timedelta(minutes=3))
    await exchange(superuser_conn, iid, bot, clock, "ikinci", age=timedelta(minutes=2))
    assert await clusterer(panel_app, clock, Scripted(vectors)).cluster(iid) == 2
    assert [g["n"] for g in await gaps(superuser_conn, iid)] == [2]
    await superuser_conn.execute("DELETE FROM conversations WHERE id = $1", first.id)
    columns = await superuser_conn.fetch("SELECT column_name FROM information_schema.columns WHERE table_name = 'knowledge_gaps'")
    assert "embedding" not in {c["column_name"] for c in columns}
    # cos(46 deg) to the deleted first question is below 0.9; to the second (22 deg apart) above.
    await exchange(superuser_conn, iid, bot, clock, "üçüncü", age=timedelta(minutes=1))
    assert await clusterer(panel_app, clock, Scripted(vectors)).cluster(iid) == 1
    assert [g["n"] for g in await gaps(superuser_conn, iid)] == [2]


async def test_an_emptied_gap_waits_for_a_member_placed_meanwhile(panel_app, http, clock, superuser_conn, pg) -> None:
    """The asker deletes the gap's only conversation while a pass places a new member in it: the
    trigger waits for the pass's lock and then sees that member, so the gap stays."""
    import asyncpg

    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    first = await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?")
    await clusterer(panel_app, clock).cluster(iid)
    gap_id = await superuser_conn.fetchval("SELECT id FROM knowledge_gaps WHERE institution_id = $1", iid)
    second = await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?", refusal="low_relevance")
    ids = await superuser_conn.fetch(
        "SELECT id, role FROM messages WHERE conversation_id = $1 ORDER BY created_at", second.id
    )
    vector = "[" + ",".join(str(x) for x in l2_normalize(axis(0))) + "]"
    placing = await asyncpg.connect(database=pg.name, **pg.superuser)
    try:
        tx = placing.transaction()
        await tx.start()
        await placing.execute("SELECT 1 FROM knowledge_gaps WHERE id = $1 FOR UPDATE", gap_id)
        await placing.execute(
            "INSERT INTO knowledge_gap_members (answer_message_id, question_message_id, gap_id, institution_id, bot_id,"
            " embedding, created_at) VALUES ($1, $2, $3, $4, $5, $6::vector, now())",
            ids[1]["id"], ids[0]["id"], gap_id, iid, bot, vector,
        )
        deleting = asyncio.create_task(superuser_conn.execute("DELETE FROM conversations WHERE id = $1", first.id))
        await asyncio.sleep(0.5)
        assert not deleting.done()  # waits for the pass
        await tx.commit()
        await deleting
    finally:
        await placing.close()
    assert [g["n"] for g in await gaps(superuser_conn, iid)] == [1]


async def test_a_note_and_its_gap_commit_together(panel_app, http, clock, superuser_conn, monkeypatch) -> None:
    """Closing the gap runs in the note's own transaction: a failure there leaves neither."""
    iid, pid, _, editor, _, bot = await editor_setup(panel_app, http, clock, superuser_conn)
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    gap = (await gaps(superuser_conn, iid))[0]["public_id"]
    import app.services.chat.gaps as module

    real = module.audit_record

    async def audit_down(*args, **kwargs):
        raise ConnectionError("database went away")

    monkeypatch.setattr(module, "audit_record", audit_down)
    try:
        response = await req(http, "POST", path(pid, f"/{gap}/resolve"), editor, {"title": "Birinci", "body_markdown": "Birinci not."})
        assert response.status_code >= 500
    except ConnectionError:
        pass
    assert (await gaps(superuser_conn, iid))[0]["status"] == "open"
    assert await superuser_conn.fetchval("SELECT count(*) FROM documents WHERE institution_id = $1 AND content_type = 'note'", iid) == 0
    monkeypatch.setattr(module, "audit_record", real)
    done = await req(http, "POST", path(pid, f"/{gap}/resolve"), editor, {"title": "İkinci", "body_markdown": "İkinci not."})
    assert done.status_code == 201, done.text
    row = await superuser_conn.fetchrow(
        "SELECT g.status, d.public_id FROM knowledge_gaps g JOIN documents d ON d.id = g.resolved_document_id WHERE g.public_id = $1", gap
    )
    assert row["status"] == "resolved" and row["public_id"] == done.json()["note"]["document"]["id"]


async def test_a_provider_refusing_every_question_marks_none_of_them(panel_app, http, clock, superuser_conn) -> None:
    """An unknown model is a bad request too: that is the configuration's fault, not the questions'."""
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    for question in ("Yaz okulu ücreti?", "Kayıt yenileme?"):
        await exchange(superuser_conn, iid, bot, clock, question)
    assert await clusterer(panel_app, clock, Scripted(retired=True)).cluster(iid) == 0
    assert await marked(superuser_conn, iid) == 0
    assert await clusterer(panel_app, clock).cluster(iid) == 2  # fixed configuration: all still there


async def test_a_lone_rejected_question_is_marked_once_a_probe_shows_the_provider_works(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    await exchange(superuser_conn, iid, bot, clock, "BROKEN soru")
    embedding = Scripted()
    assert await clusterer(panel_app, clock, embedding).cluster(iid) == 0
    assert await marked(superuser_conn, iid) == 1
    assert embedding.sent == ["probe"]  # nothing of the user's beyond the rejected call
    again = Scripted()
    await clusterer(panel_app, clock, again).cluster(iid)
    assert again.calls == 0


async def test_a_busy_bot_drains_its_backlog_in_one_pass(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    for n in range(5):
        await exchange(superuser_conn, iid, bot, clock, f"Soru {n}", age=timedelta(minutes=n + 1))
    assert await clusterer(panel_app, clock, batch=2).cluster(iid) == 5


async def test_an_expired_conversation_attracts_no_new_question(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    old = await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    await superuser_conn.execute("UPDATE conversations SET expires_at = $2 WHERE id = $1", old.id, clock.now - timedelta(seconds=1))
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    assert await clusterer(panel_app, clock).cluster(iid) == 1
    assert len(await gaps(superuser_conn, iid)) == 2


async def test_answers_held_back_are_not_read_again_in_the_same_pass(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    for n in range(3):
        await exchange(superuser_conn, iid, bot, clock, f"Soru {n}")
    out_of_budget = Scripted(exhausted=True)
    assert await clusterer(panel_app, clock, out_of_budget, batch=1).cluster(iid) == 0
    assert out_of_budget.calls == 1


async def test_a_pass_gives_way_to_an_asker_deleting_their_conversation(panel_app, http, clock, superuser_conn, pg) -> None:
    """The asker's delete holds the gap; the pass waits briefly, skips the answer and never
    deadlocks the asker. The answer is placed on the next pass."""
    import asyncpg

    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    first = await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?")
    await clusterer(panel_app, clock).cluster(iid)
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?")
    asker = await asyncpg.connect(database=pg.name, **pg.superuser)
    try:
        tx = asker.transaction()
        await tx.start()
        await asker.execute("DELETE FROM conversations WHERE id = $1", first.id)  # holds the gap's lock
        assert await asyncio.wait_for(clusterer(panel_app, clock).cluster(iid), timeout=5) == 0
        await tx.commit()
    finally:
        await asker.close()
    assert await clusterer(panel_app, clock).cluster(iid) == 1
    assert [g["n"] for g in await gaps(superuser_conn, iid)] == [1]


async def test_an_answer_placed_meanwhile_leaves_no_empty_gap(panel_app, http, clock, superuser_conn, monkeypatch) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    seeded = await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?")
    worker = clusterer(panel_app, clock)
    real = worker._embed

    async def placed_by_another_pass(*args, **kwargs):
        result = await real(*args, **kwargs)
        answer = await superuser_conn.fetchval(
            "SELECT id FROM messages WHERE conversation_id = $1 AND role = 'assistant'", seeded.id
        )
        await superuser_conn.execute(
            "INSERT INTO knowledge_gap_members (answer_message_id, institution_id, bot_id, created_at) VALUES ($1, $2, $3, now())",
            answer, iid, bot,
        )
        return result

    monkeypatch.setattr(worker, "_embed", placed_by_another_pass)
    assert await worker.cluster(iid) == 0
    assert await gaps(superuser_conn, iid) == []


async def test_a_pass_longer_than_its_lock_keeps_it(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?")
    await redis_client.delete(PASS_LOCK)
    gate = asyncio.Event()
    busy, idle = Scripted(gate=gate), Scripted()
    short = timedelta(milliseconds=300)
    running = asyncio.create_task(clusterer(panel_app, clock, busy, redis=redis_client, lock_ttl=short).run_once())
    await asyncio.sleep(1.0)  # over three lock periods
    assert await clusterer(panel_app, clock, idle, redis=redis_client, lock_ttl=short).run_once() == 0
    assert idle.calls == 0
    gate.set()
    await running
    assert await redis_client.get(PASS_LOCK) is None


async def test_a_pass_that_lost_its_lock_stops(panel_app, http, clock, superuser_conn, redis_client) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?")
    await redis_client.delete(PASS_LOCK)
    worker = clusterer(panel_app, clock, redis=redis_client, lock_ttl=timedelta(milliseconds=300))
    real = worker.cluster

    async def lock_taken_meanwhile(institution_id):
        await redis_client.set(PASS_LOCK, "another worker")
        await asyncio.sleep(0.3)
        return await real(institution_id)

    worker.cluster = lock_taken_meanwhile
    assert await worker.run_once() == 0
    assert await gaps(superuser_conn, iid) == []
    assert await redis_client.get(PASS_LOCK) is not None  # not released: it is not ours
    await redis_client.delete(PASS_LOCK)


async def test_answers_whose_write_fails_are_not_embedded_again_in_the_pass(panel_app, http, clock, superuser_conn, monkeypatch) -> None:
    from sqlalchemy.exc import DBAPIError

    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    for n in range(3):
        await exchange(superuser_conn, iid, bot, clock, f"Soru {n}")
    embedding = Scripted()
    worker = clusterer(panel_app, clock, embedding, batch=1)

    async def failing(*args, **kwargs):
        raise DBAPIError("INSERT", {}, RuntimeError("rejected"))

    monkeypatch.setattr(worker, "_place", failing)
    assert await worker.cluster(iid) == 0
    assert embedding.calls == 1


async def test_the_backlog_tells_a_tenant_session_nothing(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti?")
    assert await superuser_conn.fetchval("SELECT count(*) FROM knowledge_gap_backlog(1000) WHERE institution_id = $1", iid) == 1
    async with superuser_conn.transaction():
        await superuser_conn.execute("SELECT set_config('app.institution_id', $1, true)", str(uuid.uuid4()))
        assert await superuser_conn.fetchval("SELECT count(*) FROM knowledge_gap_backlog(1000)") == 0


async def test_a_thumbs_down_taken_back_leaves_its_gap(panel_app, http, clock, superuser_conn) -> None:
    iid, pid, _, editor, _, bot = await editor_setup(panel_app, http, clock, superuser_conn)
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?", refusal=None, rating="down")
    await clusterer(panel_app, clock).cluster(iid)
    assert len((await req(http, "GET", path(pid), editor)).json()["items"]) == 1
    await superuser_conn.execute("UPDATE feedback SET rating = 'up', reason_code = NULL WHERE institution_id = $1", iid)
    assert (await req(http, "GET", path(pid), editor)).json()["items"] == []
    # Nor does it draw the same question into its gap any more.
    await exchange(superuser_conn, iid, bot, clock, "Yaz okulu ücreti ne kadar?")
    await clusterer(panel_app, clock).cluster(iid)
    assert sorted(g["n"] for g in await gaps(superuser_conn, iid)) == [1, 1]


async def test_questions_go_in_calls_within_the_token_limit(panel_app, http, clock, superuser_conn) -> None:
    iid, _, _, _, _, bot = await editor_setup(panel_app, http, clock, superuser_conn, "owner")
    for n in range(4):
        await exchange(superuser_conn, iid, bot, clock, f"Yaz okulu ücreti ne kadar acaba {n}?")
    embedding = Scripted(max_call_tokens=25)
    assert await clusterer(panel_app, clock, embedding, call_tokens=25).cluster(iid) == 4
    assert embedding.calls == 2 and embedding.refused_for_size == 0
