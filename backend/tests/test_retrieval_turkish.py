# covers: RAG-010, RAG-011, RAG-030, RAG-031, RAG-032, RAG-033, RAG-120, EVL-064
"""Hybrid search on Turkish questions (Spec 03 §4). Acceptance: on 50 questions with suffixes,
missing Turkish letters and one-letter typos, the expected chunk is in the first 20 with the fake
embedding: recall@20 >= 95 %."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import Counter

import pytest
from sqlalchemy.exc import DataError
from sqlalchemy import text

from app.errors import ProblemError
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.fakes import FakeEmbedding
from app.services.content.vocabulary import rebuild_vocabulary
from app.services.rag.query import MAX_QUESTION_CHARS, prepare_query
from app.services.rag import retrieval
from app.services.rag.retrieval import HybridSearcher, SearchSettings, content_words, lexemes, rrf, tsquery_text
from app.services.text.normalize import fold
from tests.content_seed import public, sha
from tests.retrieval_set import CORPUS, QUESTIONS

pytestmark = [pytest.mark.db]

EMBEDDING = FakeEmbedding()


async def _institution(conn) -> uuid.UUID:
    iid = uuid.uuid4()
    await conn.execute(
        "INSERT INTO institutions (id, public_id, name, slug, status) VALUES ($1, $2, 'Search university', $3, 'active')",
        iid, public("inst"), f"search-{iid.hex[:12]}",
    )
    return iid


async def seed_bot(
    conn, iid: uuid.UUID, corpus: dict[str, tuple[str, str]], *, title: str = "Lisans Yönetmeliği", chunk_ids=None
):
    """A bot with one document whose chunks are the corpus passages; returns (bot id, key -> chunk id)."""
    bot, source, document, version = (uuid.uuid4() for _ in range(4))
    await conn.execute(
        "INSERT INTO bots (id, public_id, institution_id, name, slug) VALUES ($1, $2, $3, $4, $5)",
        bot, public("bot"), iid, "Öğrenci İşleri", f"ogrenci-{bot.hex[:8]}",
    )
    await conn.execute(
        "INSERT INTO sources (id, public_id, institution_id, bot_id, kind, tier, title, status)"
        " VALUES ($1, $2, $3, $4, 'file', 2, $5, 'active')",
        source, public("src"), iid, bot, title,
    )
    await conn.execute(
        "INSERT INTO documents (id, public_id, institution_id, source_id, bot_id, title, content_type)"
        " VALUES ($1, $2, $3, $4, $5, $6, 'pdf')",
        document, public("doc"), iid, source, bot, title,
    )
    await conn.execute(
        "INSERT INTO document_versions (id, institution_id, document_id, bot_id, version_no, sha256, byte_size, status)"
        " VALUES ($1, $2, $3, $4, 1, $5, 10, 'ready')",
        version, iid, document, bot, sha(str(version)),
    )
    await conn.execute("UPDATE documents SET current_version_id = $1 WHERE id = $2", version, document)
    ids = {}
    for ordinal, (key, (heading, body)) in enumerate(corpus.items()):
        header = f"{title} > {heading}"
        searchable = f"{header}\n{body}"
        vector = "[" + ",".join(f"{v:.6f}" for v in EMBEDDING.vector(searchable)) + "]"
        # Fixed ids when given: a tie between two chunks is broken by id, so a measurement that
        # must repeat exactly (the CI evaluation) seeds the same ids every run.
        chunk = chunk_ids(key) if chunk_ids is not None else uuid.uuid4()
        await conn.execute(
            "INSERT INTO chunks (id, institution_id, bot_id, document_version_id, ordinal, heading_path, context_header,"
            " text, text_folded, token_count, content_sha, tier, is_active, embedding, embedding_model)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 50, $10, 2, true, $11::vector, 'fake-embedding-1@768')",
            chunk, iid, bot, version, ordinal, [title, heading], header, body, fold(searchable), sha(searchable + str(bot)),
            vector,
        )
        ids[key] = chunk
    await conn.execute("UPDATE bots SET content_version = content_version + 1 WHERE id = $1", bot)
    return bot, ids


@pytest.fixture
async def corpus_bot(app_db, superuser_conn):
    iid = await _institution(superuser_conn)
    bot, ids = await seed_bot(superuser_conn, iid, CORPUS)
    assert await rebuild_vocabulary(app_db, iid, bot)
    return iid, bot, ids


# --- acceptance ------------------------------------------------------------------------------------


async def test_recall_at_20_on_the_turkish_set_is_at_least_95_percent(app_db, corpus_bot) -> None:
    iid, bot, ids = corpus_bot
    searcher = HybridSearcher(app_db, EMBEDDING)
    found: Counter[str] = Counter()
    total: Counter[str] = Counter()
    misses = []
    for question, key, kind in QUESTIONS:
        result = await searcher.search(iid, bot, prepare_query(question))
        assert len(result.candidates) <= 20
        total[kind] += 1
        if ids[key] in [c.chunk_id for c in result.candidates]:
            found[kind] += 1
        else:
            misses.append((question, key))
    recall = sum(found.values()) / len(QUESTIONS)
    assert recall >= 0.95, (recall, misses)
    # Each kind on its own, so one kind cannot hide behind the others.
    for kind in total:
        assert found[kind] / total[kind] >= 0.9, (kind, found[kind], total[kind], misses)


async def test_the_text_arms_alone_still_find_the_passage(app_db, corpus_bot) -> None:
    """The embedding provider may be down (Spec 03 §13): the two text arms on their own keep
    recall@20 >= 90 % (measured 48/50; ANDed words gave 16/50, decision record 2026-12-13-hibrit-arama)."""
    iid, bot, ids = corpus_bot
    searcher = HybridSearcher(app_db, None)
    found = 0
    for question, key, _ in QUESTIONS:
        found += ids[key] in [c.chunk_id for c in (await searcher.search(iid, bot, prepare_query(question))).candidates]
    assert found / len(QUESTIONS) >= 0.9, found


async def test_each_text_arm_alone_handles_its_own_kind(app_db, corpus_bot) -> None:
    """Without the vector arm: the stemmed arm finds suffixed words, the folded arm finds words
    typed without Turkish letters, and the vocabulary repairs a one-letter typo."""
    iid, bot, ids = corpus_bot
    searcher = HybridSearcher(app_db, None)
    cases = [
        ("Yurtlarımızdaki yerleştirmeler", "yurt", "text"),
        ("ogrenci kimlik karti", "kimlik", "folded"),
        ("bütünlme sınavı", "butunleme", "folded"),
    ]
    for question, key, arm in cases:
        result = await searcher.search(iid, bot, prepare_query(question))
        assert "embedding_unavailable" in result.flags
        hit = next(c for c in result.candidates[:3] if c.chunk_id == ids[key])
        assert arm in hit.ranks, (question, hit.ranks)
    typo = await searcher.search(iid, bot, prepare_query("bütünlme sınavı"))
    assert "butunleme" in typo.corrections["butunlme"]
    assert "sinavi" not in typo.corrections  # a word the vocabulary knows is not "corrected"


async def test_the_best_chunk_comes_with_what_citations_need(app_db, corpus_bot) -> None:
    iid, bot, ids = corpus_bot
    result = await HybridSearcher(app_db, EMBEDDING).search(iid, bot, prepare_query("Staj defteri ne zaman teslim edilir?"))
    top = result.candidates[0]
    assert top.chunk_id == ids["staj"]
    assert top.document_title == "Lisans Yönetmeliği" and top.context_header.endswith("Zorunlu staj")
    assert top.similarity is not None and 0 < top.similarity <= 1
    # The passage's own text is the nearest possible vector: similarity 1, above every other.
    heading, body = CORPUS["staj"]
    exact = await HybridSearcher(app_db, EMBEDDING).search(iid, bot, prepare_query(f"Lisans Yönetmeliği > {heading}\n{body}"))
    assert exact.candidates[0].chunk_id == ids["staj"] and exact.candidates[0].similarity == pytest.approx(1, abs=1e-3)
    assert all(c.similarity < 0.999 for c in exact.candidates[1:] if c.similarity is not None)
    assert set(top.ranks) == {"vector", "text", "folded"} and top.score > 0
    assert set(result.timings_ms) == {"query_embedding", "search", "hydrate"}


# --- what may never be found ----------------------------------------------------------------------


async def test_search_stays_inside_the_bot_and_its_searchable_chunks(app_db, superuser_conn, corpus_bot) -> None:
    iid, bot, ids = corpus_bot
    other_bot, other_ids = await seed_bot(superuser_conn, iid, {"yurt": CORPUS["yurt"]}, title="Başka bot")
    foreign_iid = await _institution(superuser_conn)
    _, foreign_ids = await seed_bot(superuser_conn, foreign_iid, {"yurt": CORPUS["yurt"]}, title="Yabancı")
    await superuser_conn.execute("UPDATE chunks SET is_active = false WHERE id = $1", ids["burs"])
    await superuser_conn.execute(
        "UPDATE chunks SET expires_at = now() - interval '1 day' WHERE id = $1", ids["erasmus"]
    )
    await superuser_conn.execute(
        "UPDATE chunks SET expires_at = now() - interval '1 day', pinned = true WHERE id = $1", ids["izin"]
    )
    searcher = HybridSearcher(app_db, EMBEDDING)
    seen = set()
    for question in ("yurt başvuruları", "başarı bursu", "erasmus başvurusu", "kayıt dondurma"):
        result = await searcher.search(iid, bot, prepare_query(question))
        seen |= {c.chunk_id for c in result.candidates}
    assert other_ids["yurt"] not in seen and foreign_ids["yurt"] not in seen
    assert ids["burs"] not in seen and ids["erasmus"] not in seen  # inactive; expired announcement
    assert ids["izin"] in seen  # expired but pinned stays (ING-071)
    # The bot of another institution is not reachable by naming it either.
    assert (await searcher.search(iid, other_bot, prepare_query("yurt"))).candidates[0].chunk_id == other_ids["yurt"]
    assert (await searcher.search(foreign_iid, bot, prepare_query("yurt"))).candidates == []


async def test_a_failing_embedding_provider_leaves_the_text_arms(app_db, corpus_bot) -> None:
    iid, bot, ids = corpus_bot
    broken = FakeEmbedding()
    broken.injection.fail_with = ProviderError(ProviderErrorKind.UNAVAILABLE, "fake", "down")
    result = await HybridSearcher(app_db, broken).search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert result.flags == ["embedding_unavailable"]
    assert result.candidates[0].chunk_id == ids["staj"] and "vector" not in result.candidates[0].ranks


async def test_search_settings_bound_each_arm_and_the_fused_list(app_db, corpus_bot) -> None:
    iid, bot, _ = corpus_bot
    narrow = HybridSearcher(app_db, EMBEDDING, SearchSettings(arm_limit=5, fused_limit=3))
    result = await narrow.search(iid, bot, prepare_query("öğrenci"))
    assert len(result.candidates) == 3
    assert all(rank <= 5 for c in result.candidates for rank in c.ranks.values())


# --- question preparation and fusion ---------------------------------------------------------------


def test_questions_are_cleaned_measured_and_their_language_guessed() -> None:
    prepared = prepare_query("  Kayıt​ yenileme ne zaman?  ")
    assert prepared.text == "Kayıt yenileme ne zaman?" and prepared.terms == ("kayit", "yenileme", "ne", "zaman")
    assert prepared.language == "tr"
    assert prepare_query("When is the course registration?").language == "en"
    assert prepare_query("kayit ne zaman").language == "tr"  # common words without Turkish letters
    assert prepare_query("Erasmus", default_language="en").language == "en"  # nothing to go on
    for bad, code in (("   ​ ", "question_empty"), ("a" * (MAX_QUESTION_CHARS + 1), "question_too_long")):
        with pytest.raises(ProblemError) as raised:
            prepare_query(bad)
        assert raised.value.code == code
    assert len(prepare_query("a" * MAX_QUESTION_CHARS).text) == MAX_QUESTION_CHARS
    # Within the raw bound, what counts is the normalized length; beyond it, nothing is normalized.
    assert prepare_query("a" + "\u200b" * 3000 + "b").text == "ab"

    def never(_text):
        raise AssertionError("normalized")

    import app.services.rag.query as query_module

    original = query_module.normalize_text
    query_module.normalize_text = never
    try:
        with pytest.raises(ProblemError) as raised:
            prepare_query("a" * (4 * MAX_QUESTION_CHARS + 1))
        assert raised.value.code == "question_too_long"
    finally:
        query_module.normalize_text = original


def test_rrf_counts_a_chunk_once_and_breaks_ties_deterministically() -> None:
    a, b, c = uuid.UUID(int=1), uuid.UUID(int=2), uuid.UUID(int=3)
    fused = rrf({"vector": [a, b, a], "text": [b], "folded": [c]})
    assert [item[0] for item in fused] == [b, a, c]
    assert fused[0][2] == {"vector": 2, "text": 1} and fused[1][2] == {"vector": 1}
    assert fused[0][1] == pytest.approx(1 / 62 + 1 / 61)
    assert tsquery_text(["yurt", "basvru"], {"basvru": ["basvuru", "basvurusu"]}) == "'yurt' | 'basvru' | 'basvuru' | 'basvurusu'"


async def test_a_chunk_that_stops_being_searchable_during_a_search_is_dropped(app_db, superuser_conn, corpus_bot) -> None:
    """The arms and the final read are separate statements; a chunk deactivated in between (a
    review rejection, a delete) must not reach the answer."""
    iid, bot, ids = corpus_bot
    searcher = HybridSearcher(app_db, EMBEDDING)
    real_details = searcher._details

    async def deactivate_then_read(institution_id, bot_id, chunk_ids, vector):
        await superuser_conn.execute("UPDATE chunks SET is_active = false WHERE id = $1", ids["staj"])
        return await real_details(institution_id, bot_id, chunk_ids, vector)

    searcher._details = deactivate_then_read
    result = await searcher.search(iid, bot, prepare_query("zorunlu staj defteri"))
    assert ids["staj"] not in [c.chunk_id for c in result.candidates] and result.candidates


async def test_the_stemmed_arm_matches_words_with_turkish_letters(app_db, corpus_bot) -> None:
    """`tsv` keeps Turkish letters, so the stemmed arm must search the question's own letters:
    folded words never match its stems, which keep those letters."""
    iid, bot, ids = corpus_bot
    searcher = HybridSearcher(app_db, None)
    # Every content word's stem holds a Turkish letter, so only the unfolded words can match.
    for question, key in (("Bütünlemeye girebilir miyim?", "butunleme"), ("Yerleştirmeler nasıl puanlanıyor?", "yurt")):
        result = await searcher.search(iid, bot, prepare_query(question))
        hit = next(c for c in result.candidates[:3] if c.chunk_id == ids[key])
        assert "text" in hit.ranks, (question, hit.ranks)


async def test_a_failing_vector_query_or_embedding_transport_leaves_the_text_arms(app_db, corpus_bot) -> None:
    iid, bot, ids = corpus_bot
    searcher = HybridSearcher(app_db, EMBEDDING)

    async def broken(*_args):
        raise RuntimeError("statement timeout")

    searcher._vector = broken
    result = await searcher.search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert result.flags == ["vector_unavailable"] and result.candidates[0].chunk_id == ids["staj"]

    class Hanging(FakeEmbedding):
        async def embed(self, texts, task):
            raise TimeoutError

    result = await HybridSearcher(app_db, Hanging()).search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert result.flags == ["embedding_unavailable"] and result.candidates[0].chunk_id == ids["staj"]


async def test_capital_letters_match_the_way_postgres_lowercased_the_passage(app_db, superuser_conn) -> None:
    """`tsv` was lowercased by Postgres (I -> i); the question goes to Postgres as typed, so
    "ISPARTA" meets "Isparta" in the stemmed arm too (Turkish lowering in Python would give a dotless i)."""
    iid = await _institution(superuser_conn)
    bot, ids = await seed_bot(superuser_conn, iid, {"x": ("Kampüsler", "Isparta yerleşkesinde laboratuvar dersleri yapılır.")})
    result = await HybridSearcher(app_db, None).search(iid, bot, prepare_query("ISPARTA"))
    assert result.candidates and "text" in result.candidates[0].ranks


async def test_question_words_get_no_typo_alternatives(app_db, corpus_bot) -> None:
    iid, bot, _ = corpus_bot
    # Without the stopword rule "icin" would pull in "ici" and "icinde", "neden" "nedenle".
    result = await HybridSearcher(app_db, None).search(iid, bot, prepare_query("burs için neden nedir hangi"))
    assert not set(result.corrections) & {"icin", "neden", "nedir", "hangi"}, result.corrections


async def test_a_failing_text_arm_leaves_the_others_and_all_failing_raises(app_db, corpus_bot) -> None:
    iid, bot, ids = corpus_bot
    searcher = HybridSearcher(app_db, EMBEDDING)
    real_text = searcher._text

    async def broken(s, *_args):
        await s.execute(text("SELECT 1 / 0"))  # aborts the statement inside the savepoint

    searcher._folded = broken
    result = await searcher.search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert result.flags == ["folded_unavailable"]
    top = result.candidates[0]
    assert top.chunk_id == ids["staj"] and set(top.ranks) == {"vector", "text"}  # text ran after the failure

    async def text_in_the_folded_slot(s, *args):
        return await real_text(s, *args), {}

    searcher._text = broken
    searcher._folded = text_in_the_folded_slot
    result = await searcher.search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert result.flags == ["text_unavailable"] and "folded" in result.candidates[0].ranks  # ran after the failure

    searcher._folded = text_in_the_folded_slot
    searcher._text = real_text

    async def lost(*_args):
        raise TimeoutError("pool")

    searcher._details = lost  # every arm answered, the final read fails
    with pytest.raises(ProblemError) as raised:
        await searcher.search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert raised.value.status == 503 and raised.value.code == "search_unavailable"

    searcher._text = broken
    searcher._folded = broken
    searcher._vector = broken
    with pytest.raises(ProblemError) as raised:  # an outage, not "nothing found": 503 (Spec 03 section 13)
        await searcher.search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert raised.value.status == 503 and raised.value.code == "search_unavailable"


async def test_vectors_of_another_embedding_model_are_never_compared(app_db, superuser_conn, corpus_bot) -> None:
    iid, bot, ids = corpus_bot
    await superuser_conn.execute("UPDATE chunks SET embedding_model = 'other-model@768' WHERE id = $1", ids["staj"])
    heading, body = CORPUS["staj"]
    result = await HybridSearcher(app_db, EMBEDDING).search(iid, bot, prepare_query(f"Lisans Yönetmeliği > {heading}\n{body}"))
    staj = next(c for c in result.candidates if c.chunk_id == ids["staj"])  # the text arms still find it
    assert "vector" not in staj.ranks and staj.similarity is None


async def test_every_candidate_gets_its_exact_similarity_whichever_arm_found_it(app_db, corpus_bot) -> None:
    """The answerability gate judges the LLM's context by similarity: a chunk only the text arms
    found must carry one too, and it is the same value the vector arm would have computed."""
    iid, bot, _ = corpus_bot
    question = prepare_query("zorunlu staj kaç iş günü")
    narrow_searcher = HybridSearcher(app_db, EMBEDDING)

    async def nothing_near(*_args, **_kwargs):
        return []

    narrow_searcher._vector = nothing_near  # the embedding answered; the vector arm found nothing
    narrow = await narrow_searcher.search(iid, bot, question)
    text_only = [c for c in narrow.candidates if "vector" not in c.ranks]
    assert len(text_only) == len(narrow.candidates)
    assert text_only and all(c.similarity is not None and -1 <= c.similarity <= 1 for c in text_only)
    wide = await HybridSearcher(app_db, EMBEDDING).search(iid, bot, question)
    exact = {c.chunk_id: c.similarity for c in wide.candidates}
    for c in text_only:
        if c.chunk_id in exact:
            assert c.similarity == pytest.approx(exact[c.chunk_id], abs=1e-6)

    searcher = HybridSearcher(app_db, EMBEDDING)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("vector index")

    searcher._vector = broken  # the embedding answered, only the vector arm's query failed
    degraded = await searcher.search(iid, bot, question)
    assert "vector_unavailable" in degraded.flags and all(c.similarity is not None for c in degraded.candidates)
    # A similarity expression that fails in the final read (a vector pgvector refuses) costs the
    # similarities, not the answer.
    flaky = HybridSearcher(app_db, EMBEDDING)
    real_details = flaky._details

    class PgvectorRefusal(Exception):
        sqlstate = "22000"

    async def refuses_vectors(institution_id, bot_id, chunk_ids, vector):
        if vector is not None:
            raise DataError("SELECT", {}, PgvectorRefusal("different vector dimensions"))
        return await real_details(institution_id, bot_id, chunk_ids, vector)

    flaky._details = refuses_vectors
    kept = await flaky.search(iid, bot, question)
    assert kept.candidates and "similarity_unavailable" in kept.flags and all(c.similarity is None for c in kept.candidates)
    without = await HybridSearcher(app_db, None).search(iid, bot, question)
    assert all(c.similarity is None for c in without.candidates)  # no question vector: no score


async def test_a_vector_pgvector_refuses_costs_the_similarities_not_the_answer(app_db, corpus_bot) -> None:
    """A real pgvector error (wrong dimension under the right label): the vector arm fails, the
    final read retries without similarities, the text arms still answer."""
    iid, bot, _ = corpus_bot

    class Truncated(FakeEmbedding):
        async def embed(self, texts, task):
            return [vector[:3] for vector in await super().embed(texts, task)]

    result = await HybridSearcher(app_db, Truncated()).search(iid, bot, prepare_query("zorunlu staj kaç iş günü"))
    assert "vector_unavailable" in result.flags and "similarity_unavailable" in result.flags
    assert result.candidates and all(c.similarity is None for c in result.candidates)


@pytest.mark.parametrize("failure", ["pool", "other_data_error"])
async def test_only_pgvector_refusing_the_vector_is_retried(app_db, corpus_bot, failure) -> None:
    """A lost connection or any other statement error is one 503, not a second wait."""
    iid, bot, _ = corpus_bot
    searcher = HybridSearcher(app_db, EMBEDDING)
    calls = []

    class InvalidText(Exception):
        sqlstate = "22P02"

    async def fails(*args):
        calls.append(args[-1] is not None)
        if failure == "pool":
            raise TimeoutError("pool")
        raise DataError("SELECT", {}, InvalidText("invalid input syntax"))

    searcher._details = fails
    with pytest.raises(ProblemError) as raised:
        await searcher.search(iid, bot, prepare_query("zorunlu staj kaç iş günü"))
    assert raised.value.status == 503 and calls == [True]


async def test_a_busy_bot_uses_spare_budget_but_not_the_reserve_of_an_active_bot(app_db, corpus_bot) -> None:
    """Process budget 8 (reserve 4), share 2. Another bot asked a moment ago: the busy bot gets
    its 2, then the spare budget down to the reserve, then stops; the other bot is still answered."""
    iid, bot, _ = corpus_bot
    searcher = HybridSearcher(app_db, EMBEDDING, SearchSettings(query_embeddings_per_minute=8, query_embeddings_per_bot_per_minute=2))
    assert (await searcher.search(iid, bot, prepare_query("staj"))).flags == []  # 8 -> 7, the bot is active
    busy = uuid.uuid4()
    flags = [(await searcher.search(iid, busy, prepare_query("staj"))).flags for _ in range(5)]
    assert flags == [[], [], [], ["embedding_rate_limited"], ["embedding_rate_limited"]]  # 7 -> 4 = reserve
    other = await searcher.search(iid, bot, prepare_query("zorunlu staj kaç iş günü"))
    assert other.flags == [] and "vector" in other.candidates[0].ranks


async def test_a_lone_busy_bot_may_use_the_whole_budget(app_db, corpus_bot) -> None:
    iid, _, _ = corpus_bot
    searcher = HybridSearcher(app_db, EMBEDDING, SearchSettings(query_embeddings_per_minute=8, query_embeddings_per_bot_per_minute=2))
    lone = uuid.uuid4()
    flags = [(await searcher.search(iid, lone, prepare_query("staj"))).flags for _ in range(9)]
    assert flags == [[]] * 8 + [["embedding_rate_limited"]]


def test_a_bot_quiet_for_a_minute_no_longer_holds_the_reserve() -> None:
    searcher = HybridSearcher(None, EMBEDDING)
    now = [100.0]
    searcher._monotonic = lambda: now[0]
    a, b = uuid.UUID(int=1), uuid.UUID(int=2)
    searcher._bot_budget(a)
    searcher._bot_budget(b)
    assert searcher._another_bot_active(b)
    now[0] += 59.9
    assert searcher._another_bot_active(b)
    now[0] += 0.2
    assert not searcher._another_bot_active(b) and not searcher._another_bot_active(uuid.UUID(int=3))
    searcher._bot_budget(a)  # a asks again: active from now on, whenever it first asked
    now[0] += 59.0
    assert searcher._another_bot_active(b)


def test_every_lexeme_is_quoted_and_question_words_go_last() -> None:
    # Unquoted, "-1234" would read as NOT '1234' and "a:b" as a weight; quoted they are lexemes.
    assert tsquery_text(["1234a"], {"1234a": ["-1234", "a:b"]}) == "'1234a' | '-1234' | 'a:b'"
    assert tsquery_text(["o'neil", "a\\b"]) == "'o''neil' | 'a\\\\b'"
    assert content_words(["ne", "zaman", "staj", "nasıl"]) == ["staj"]
    assert content_words(["What", "the"]) == ["What", "the"]  # nothing else left: keep them


async def test_a_lost_text_connection_keeps_the_vector_result(app_db, corpus_bot, monkeypatch) -> None:
    iid, bot, ids = corpus_bot
    real = retrieval.tenant_session
    calls = []

    def first_call_fails(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:  # the text arms open their session first
            raise TimeoutError("pool")
        return real(*args, **kwargs)

    monkeypatch.setattr(retrieval, "tenant_session", first_call_fails)
    result = await HybridSearcher(app_db, EMBEDDING).search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert sorted(result.flags) == ["folded_unavailable", "text_unavailable"]
    assert result.candidates[0].chunk_id == ids["staj"] and set(result.candidates[0].ranks) == {"vector"}


async def test_english_question_words_do_not_reach_the_stemmed_arm(app_db, superuser_conn) -> None:
    """The `turkish` config drops Turkish stopwords itself, not English ones: "what about" would
    match every English passage."""
    iid = await _institution(superuser_conn)
    corpus = {"noise": ("FAQ", "What about this? What about that? What was it all about?"), "staj": CORPUS["staj"]}
    bot, ids = await seed_bot(superuser_conn, iid, corpus)
    result = await HybridSearcher(app_db, None).search(iid, bot, prepare_query("What about staj"))
    assert [c.chunk_id for c in result.candidates] == [ids["staj"]]


def test_turkish_typed_without_its_letters_stays_turkish() -> None:
    # "a", "on", "is", "can" are Turkish once folded: a suffix, ten, "is" with its letter, a name.
    for question in ("Erasmus'a basvuru", "on gun icinde izin", "is yeri stajı", "Can hoca ofis saati"):
        assert prepare_query(question).language == "tr", question
    assert prepare_query("What does the exchange office do?").language == "en"


async def test_decimals_and_dates_are_searched_as_one_word(app_db, superuser_conn) -> None:
    """Postgres keeps "2.50" and "15.09.2025" as single lexemes; split, they never match."""
    async with app_db.sessions() as s:
        found = await lexemes(s, "simple", "2.50 ortalama 15.09.2025 ogr-isleri@sdu.edu.tr bilgi-islem.sdu.edu.tr 2024-2025")
    assert {"2.50", "15.09.2025", "ogr-isleri@sdu.edu.tr", "bilgi-islem.sdu.edu.tr", "2024", "-2025"} <= set(found)
    assert found[:2] == ["2.50", "ortalama"]  # question order
    iid = await _institution(superuser_conn)
    corpus = {
        "gpa": ("Onur listesi", "Genel not ortalaması 3.50 ve üzeri olan öğrenciler onur listesine girer."),
        "other": ("Burs", "Ortalaması 2 ile 50 arasında puan alan öğrenciler başvurabilir."),
    }
    bot, ids = await seed_bot(superuser_conn, iid, corpus)
    result = await HybridSearcher(app_db, None).search(iid, bot, prepare_query("3.50"))
    assert [c.chunk_id for c in result.candidates] == [ids["gpa"]]


def test_names_with_turkish_letters_do_not_make_an_english_question_turkish() -> None:
    assert prepare_query("When does registration open at Süleyman Demirel Üniversitesi?").language == "en"
    assert prepare_query("Is there a dorm?").language == "en"
    assert prepare_query("What about Süleyman Demirel Üniversitesi?").language == "en"  # names do not vote
    assert prepare_query("What is the deadline for bütünleme?").language == "en"  # one Turkish word is one vote
    assert prepare_query("Öğrenci belgesi", default_language="en").language == "tr"  # the first word may be capitalised
    assert prepare_query("ÖĞRENCİ BELGESİ NEREDEN ALINIR").language == "tr"


async def test_headings_emails_and_dates_are_searched_as_postgres_stored_them(app_db, superuser_conn) -> None:
    iid = await _institution(superuser_conn)
    corpus = {
        "heading": ("Yatay Geçiş", "Başvurular dönem başında alınır ve komisyonca değerlendirilir."),
        "email": ("İletişim", "Sorularınızı basvuru@sdu.edu.tr adresine gönderebilirsiniz."),
        "date": ("Takvim", "Kayıtlar 15.09.2024 tarihinde başlar."),
    }
    bot, ids = await seed_bot(superuser_conn, iid, corpus)
    assert await rebuild_vocabulary(app_db, iid, bot)
    searcher = HybridSearcher(app_db, None)
    # The heading is folded too: typed without Turkish letters it is still found.
    result = await searcher.search(iid, bot, prepare_query("yatay gecis"))
    assert result.candidates[0].chunk_id == ids["heading"] and "folded" in result.candidates[0].ranks
    # An email address is one lexeme in Postgres; split into parts it would never match.
    result = await searcher.search(iid, bot, prepare_query("basvuru@sdu.edu.tr adresi"))
    hit = result.candidates[0]
    assert hit.chunk_id == ids["email"] and {"text", "folded"} <= set(hit.ranks)
    # A date is never "corrected" into another date.
    result = await searcher.search(iid, bot, prepare_query("15.09.2025 kayıt"))
    assert "15.09.2025" not in result.corrections


async def test_question_embeddings_have_their_own_budget_and_never_wait(app_db, corpus_bot) -> None:
    """Over the per-process budget the question is answered from the text arms at once; the
    provider quota stays for ingestion (ING-051)."""
    iid, bot, ids = corpus_bot
    searcher = HybridSearcher(app_db, EMBEDDING, SearchSettings(query_embeddings_per_minute=1))
    first = await searcher.search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert first.flags == [] and "vector" in first.candidates[0].ranks
    second = await searcher.search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert second.flags == ["embedding_rate_limited"] and second.candidates[0].chunk_id == ids["staj"]
    assert "vector" not in second.candidates[0].ranks


def test_search_settings_come_from_the_config() -> None:
    from app.config import Settings
    from app.services.rag.retrieval import search_settings

    settings = Settings(
        _env_file=None, search_query_embeddings_per_minute=7, search_query_embeddings_per_bot_per_minute=7,
        search_arm_limit=11, search_embedding_timeout_ms=333,
    )
    mapped = search_settings(settings)
    assert (mapped.query_embeddings_per_minute, mapped.arm_limit, mapped.embedding_timeout_ms) == (7, 11, 333)
    assert search_settings(Settings(_env_file=None, search_query_embeddings_per_bot_per_minute=5)).query_embeddings_per_bot_per_minute == 5
    # An existing process budget below the share's default still boots; the share is clamped.
    clamped = search_settings(Settings(_env_file=None, search_query_embeddings_per_minute=20))
    assert (clamped.query_embeddings_per_minute, clamped.query_embeddings_per_bot_per_minute) == (20, 20)


async def test_what_postgres_keeps_whole_is_found_whole_and_nothing_is_an_operator(app_db, superuser_conn) -> None:
    iid = await _institution(superuser_conn)
    corpus = {
        "email": ("İletişim", "Öğrenci işleri: ogr-isleri@sdu.edu.tr adresine yazın."),
        "year": ("Takvim", "2024-2025 akademik yılı güz dönemi eylülde başlar."),
        "grade": ("Notlar", "Harf notu AA ile FF arasındadır."),
    }
    bot, ids = await seed_bot(superuser_conn, iid, corpus)
    searcher = HybridSearcher(app_db, None)
    result = await searcher.search(iid, bot, prepare_query("ogr-isleri@sdu.edu.tr"))
    assert result.candidates[0].chunk_id == ids["email"] and {"text", "folded"} <= set(result.candidates[0].ranks)
    assert await rebuild_vocabulary(app_db, iid, bot)
    result = await searcher.search(iid, bot, prepare_query("2024-2025 takvimi"))
    assert result.candidates[0].chunk_id == ids["year"]
    # "-2026" is the second year of "2025-2026", not a typo of the stored "-2025".
    loose = HybridSearcher(app_db, None, SearchSettings(typo_similarity=0.2))  # years are trigram-close
    result = await loose.search(iid, bot, prepare_query("2025-2026 takvimi"))
    assert "-2026" not in result.corrections and "2025" not in result.corrections
    # Text search syntax in a question is only text: "-" negates nothing, "not" (a grade) is a word.
    result = await searcher.search(iid, bot, prepare_query('"notu" -harf OR !takvim & yurt:* <-> not'))
    found = {c.chunk_id for c in result.candidates}
    assert {ids["grade"], ids["year"]} <= found  # "-harf" and "!takvim" match their words


async def test_a_slow_embedding_provider_does_not_hold_the_question(app_db, corpus_bot) -> None:
    """Past the cap the text arms answer alone, and they do not wait for the provider."""
    iid, bot, ids = corpus_bot

    class Slow(FakeEmbedding):
        async def embed(self, texts, task):
            await asyncio.sleep(5)
            return await super().embed(texts, task)

    searcher = HybridSearcher(app_db, Slow(), SearchSettings(embedding_timeout_ms=200))
    started = time.perf_counter()
    result = await searcher.search(iid, bot, prepare_query("zorunlu staj kaç gün"))
    assert time.perf_counter() - started < 2
    assert result.flags == ["embedding_unavailable"] and result.candidates[0].chunk_id == ids["staj"]


async def test_english_question_words_that_are_turkish_once_folded_stay_for_turkish(app_db, superuser_conn) -> None:
    """Folded "is" is the Turkish word for work: dropped from an English question, kept in a Turkish one."""
    iid = await _institution(superuser_conn)
    corpus = {
        "job": ("İş yeri", "İş yeri eğitimi son sınıfta yapılır."),
        "deadline": ("Son gün", "Deadline for the application is in May."),
        "noise": ("FAQ", "It is what it is, is it not?"),
    }
    bot, ids = await seed_bot(superuser_conn, iid, corpus)
    assert await rebuild_vocabulary(app_db, iid, bot)
    searcher = HybridSearcher(app_db, None)
    english = await searcher.search(iid, bot, prepare_query("What is the deadline?"))
    assert [c.chunk_id for c in english.candidates] == [ids["deadline"]]
    turkish = await searcher.search(iid, bot, prepare_query("is yeri"))
    job = next(c for c in turkish.candidates if c.chunk_id == ids["job"])
    assert job.ranks["folded"] == 1  # "is" and "yeri" both kept: the job passage matches most
    assert content_words(["is", "can", "deadline"], "en") == ["deadline"]
    assert content_words(["is", "yeri"], "tr") == ["is", "yeri"]


async def test_a_question_without_a_vector_spends_no_share(app_db, corpus_bot) -> None:
    iid, bot, _ = corpus_bot
    searcher = HybridSearcher(app_db, EMBEDDING, SearchSettings(query_embeddings_per_minute=2, query_embeddings_per_bot_per_minute=2))
    flood = uuid.uuid4()
    for _ in range(2):
        await searcher.search(iid, flood, prepare_query("staj"))  # the process budget is now empty
    refused = await searcher.search(iid, bot, prepare_query("staj"))
    assert refused.flags == ["embedding_rate_limited"]
    assert searcher._bot_budgets[bot].try_take(2)  # the refused question left the bot's share whole


def test_the_per_bot_budgets_stay_bounded_and_forget_the_idlest(monkeypatch) -> None:
    import app.services.rag.retrieval as retrieval

    monkeypatch.setattr(retrieval, "MAX_BOT_BUDGETS", 2)
    searcher = HybridSearcher(None, EMBEDDING)
    a, b, c = (uuid.UUID(int=i) for i in (1, 2, 3))
    first_a = searcher._bot_budget(a)
    searcher._bot_budget(b)
    assert searcher._bot_budget(a) is first_a  # used again: now the most recent
    searcher._bot_budget(c)  # evicts b, the idlest
    assert list(searcher._bot_budgets) == [a, c]


async def test_a_doe_run_can_turn_the_text_arms_off(app_db, corpus_bot) -> None:
    """Factor B at -1 is the vector arm alone; E at -1 drops the folded arm and its typo
    corrections (Spec 06 section 8). The product keeps both on."""
    iid, bot, _ = corpus_bot
    assert SearchSettings().text_arm and SearchSettings().folded_arm
    question = prepare_query("bütünlme sınavı")
    cases = [((False, False), {"vector"}), ((True, False), {"vector", "text"}), ((True, True), {"vector", "text", "folded"})]
    for (text_arm, folded_arm), allowed in cases:
        searcher = HybridSearcher(app_db, EMBEDDING, SearchSettings(text_arm=text_arm, folded_arm=folded_arm))
        result = await searcher.search(iid, bot, question)
        arms = {arm for c in result.candidates for arm in c.ranks}
        assert result.candidates and arms <= allowed, (text_arm, folded_arm, arms)
        assert bool(result.corrections) is folded_arm
        assert not [f for f in result.flags if f.endswith("_unavailable")]
    with pytest.raises(ProblemError):  # the vector arm alone, and no embedding: nothing answers
        await HybridSearcher(app_db, None, SearchSettings(text_arm=False, folded_arm=False)).search(iid, bot, question)
