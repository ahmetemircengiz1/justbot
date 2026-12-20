# covers: RAG-110, ING-052, SEC-063
"""Bot profile vectors: what they are built from, when they are rebuilt, what they cost."""

from __future__ import annotations

import pytest

from app.db import tenant_session
from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.embedding import EmbeddingTask, cosine
from app.providers.fakes import FakeEmbedding
from app.services.content.embedding import embedding_label
from app.services.limits import quota
from app.services.routing.profiles import ProfileBuilder, combine
from tests.content_seed import seed_content
from tests.test_members import join, new_institution, req
from tests.test_panel_sessions import (  # noqa: F401  (fixtures)
    clock,
    http,
    panel_app,
)

pytestmark = [pytest.mark.db, pytest.mark.redis]


def literal(vector) -> str:
    return "[" + ",".join(str(v) for v in vector) + "]"


async def stored(conn, bot) -> tuple[list[float] | None, int | None, str | None]:
    row = await conn.fetchrow(
        "SELECT profile_embedding::text AS v, profile_version, profile_model FROM bots WHERE id = $1", bot
    )
    return (None if row["v"] is None else [float(x) for x in row["v"].strip("[]").split(",")]), row["profile_version"], row["profile_model"]


async def describe(conn, bot, description: str, questions: list[str]) -> None:
    await conn.execute(
        "UPDATE bots SET description = $2, sample_questions = $3, profile_version = NULL WHERE id = $1", bot, description, questions
    )


async def test_a_profile_is_the_mean_of_the_description_the_questions_and_the_passages(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Erasmus")
    fake = FakeEmbedding()
    passage = fake.vector("erasmus hibe basvurusu")
    await superuser_conn.execute(
        "UPDATE chunks SET embedding = $2::text::vector, embedding_model = $3 WHERE id = $1",
        content.chunk, literal(passage), embedding_label(fake),
    )
    await describe(superuser_conn, content.bot, "Erasmus hibeleri", ["Hibe ne zaman yatar?", "Hangi ülkeler var?"])
    assert await ProfileBuilder(app_db, fake).build(iid, content.bot) is True
    vector, version, model = await stored(superuser_conn, content.bot)
    expected = combine([*(fake.vector(t) for t in ("Erasmus hibeleri", "Hibe ne zaman yatar?", "Hangi ülkeler var?")), passage])
    assert cosine(vector, expected) == pytest.approx(1.0, abs=1e-5)
    assert (version, model) == (0, embedding_label(fake))
    assert fake.calls == [(1, EmbeddingTask.DOCUMENT), (2, EmbeddingTask.QUERY)]
    assert await ProfileBuilder(app_db, fake).build(iid, content.bot) is False  # current: nothing is paid again


async def test_a_bot_with_nothing_to_describe_it_has_no_vector_and_costs_nothing(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Bos")  # its one passage was never embedded
    fake = FakeEmbedding()
    assert await ProfileBuilder(app_db, fake).build(iid, content.bot) is True
    assert await stored(superuser_conn, content.bot) == (None, 0, embedding_label(fake))
    assert fake.calls == []


async def test_the_worker_finds_what_is_behind_and_one_failing_bot_does_not_stop_the_rest(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    broken = await seed_content(superuser_conn, iid, "Kirik")
    fine = await seed_content(superuser_conn, iid, "Saglam")
    await superuser_conn.execute(
        "UPDATE bots SET profile_version = content_version, profile_model = $2 WHERE id <> ALL($1::uuid[])",
        [broken.bot, fine.bot], embedding_label(FakeEmbedding()),
    )
    await describe(superuser_conn, broken.bot, "kirik bot", [])
    await describe(superuser_conn, fine.bot, "saglam bot", [])

    class Refuses(FakeEmbedding):
        async def embed(self, texts, task):
            if texts == ["kirik bot"]:
                raise ProviderError(ProviderErrorKind.UNAVAILABLE, "fake", "down")
            return await super().embed(texts, task)

    assert await ProfileBuilder(app_db, Refuses()).run_once() == 1
    assert (await stored(superuser_conn, fine.bot))[1] == 0
    assert (await stored(superuser_conn, broken.bot))[1] is None  # still behind: tried again later
    assert await ProfileBuilder(app_db, FakeEmbedding()).run_once() == 1


async def test_a_change_made_while_the_provider_answers_is_not_lost(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Yaris")
    await describe(superuser_conn, content.bot, "eski tarif", [])

    class Slow(FakeEmbedding):
        async def embed(self, texts, task):
            await describe(superuser_conn, content.bot, "yeni tarif", [])
            return await super().embed(texts, task)

    assert await ProfileBuilder(app_db, Slow()).build(iid, content.bot) is False
    assert (await stored(superuser_conn, content.bot))[:2] == (None, None)


async def test_its_embeddings_are_booked_on_the_bots_institution(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Butce")
    await describe(superuser_conn, content.bot, "bir tarif", [])
    seen = []

    class Watched(FakeEmbedding):
        async def embed(self, texts, task):
            seen.append(quota._scope.get())
            return await super().embed(texts, task)

    await ProfileBuilder(app_db, Watched()).build(iid, content.bot)
    assert [(s.institution_id, s.bot_id) for s in seen] == [(str(iid), str(content.bot))]


async def test_a_bot_of_another_institution_is_not_built(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    other, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, other, "Baska")
    fake = FakeEmbedding()
    assert await ProfileBuilder(app_db, fake).build(iid, content.bot) is False
    assert fake.calls == []


async def test_an_edit_of_the_description_or_the_questions_makes_the_profile_stale(panel_app, http, clock, superuser_conn) -> None:
    iid, pid = await new_institution(superuser_conn)
    owner = await join(panel_app, http, clock, superuser_conn, iid, "owner")
    content = await seed_content(superuser_conn, iid, "Duzen")
    path = f"/{pid}/bots/{content.bot_public}"
    builder = ProfileBuilder(panel_app.state.db, FakeEmbedding())
    for change, stale in (
        ({"description": "Yeni tarif"}, True),
        ({"sample_questions": ["Kayıt ne zaman?"]}, True),
        ({"description": "Yeni tarif"}, False),  # the same text again
    ):
        await builder.build(iid, content.bot)
        assert (await req(http, "PATCH", path, owner, change)).status_code == 200
        assert ((await stored(superuser_conn, content.bot))[1] is None) is stale, change


async def test_one_worker_builds_a_bot_at_a_time(panel_app, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Kilit")
    await superuser_conn.execute(
        "UPDATE bots SET profile_version = content_version, profile_model = $2 WHERE id <> $1",
        content.bot, embedding_label(FakeEmbedding()),
    )
    redis = panel_app.state.redis
    key = f"bot_profile:{content.bot}"
    await redis.set(key, "1", px=60_000)
    builder = ProfileBuilder(panel_app.state.db, FakeEmbedding(), redis)
    assert await builder.run_once() == 0
    await redis.delete(key)
    assert await builder.run_once() == 1
    assert await redis.exists(key) == 0  # let go once built: the next change is picked up at once


async def test_the_app_role_reads_no_stale_bot_outside_its_tenant(app_db, superuser_conn) -> None:
    from sqlalchemy import text

    iid, _ = await new_institution(superuser_conn)
    other, _ = await new_institution(superuser_conn)
    await seed_content(superuser_conn, other, "Gizli")
    async with tenant_session(app_db, iid) as s:
        assert (await s.execute(text("SELECT count(*) FROM bots"))).scalar_one() == 0


async def test_a_profile_of_another_embedding_model_is_built_again(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Model")
    builder = ProfileBuilder(app_db, FakeEmbedding())
    await superuser_conn.execute("UPDATE bots SET description = 'Harç' WHERE id = $1", content.bot)
    assert await builder.build(iid, content.bot)
    assert not await builder.build(iid, content.bot)  # current
    await superuser_conn.execute("UPDATE bots SET profile_model = 'old-model@768' WHERE id = $1", content.bot)
    listed = await superuser_conn.fetch("SELECT bot_id FROM stale_bot_profiles(1000, $1)", embedding_label(FakeEmbedding()))
    assert content.bot in {r["bot_id"] for r in listed}
    assert await builder.build(iid, content.bot)
    assert (await stored(superuser_conn, content.bot))[2] == embedding_label(FakeEmbedding())


async def test_a_profile_waits_for_passages_of_another_model(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Gecis")
    fake = FakeEmbedding()
    vector = literal(fake.vector("bir metin"))
    await superuser_conn.execute(  # an older profile under today's label no longer follows the content
        "UPDATE bots SET profile_embedding = $2::text::vector, profile_model = $3, profile_version = content_version - 1 WHERE id = $1",
        content.bot, vector, embedding_label(fake),
    )
    await superuser_conn.execute(
        "UPDATE chunks SET embedding = $2::text::vector, embedding_model = 'old-model@768', is_active = true WHERE id = $1",
        content.chunk, vector,
    )
    assert not await ProfileBuilder(app_db, fake).build(iid, content.bot)
    assert fake.calls == [] and await stored(superuser_conn, content.bot) == (None, None, None)
    await superuser_conn.execute("UPDATE chunks SET embedding_model = $2 WHERE id = $1", content.chunk, embedding_label(fake))
    assert await ProfileBuilder(app_db, fake).build(iid, content.bot)
    assert (await stored(superuser_conn, content.bot))[0] is not None


async def test_an_expired_passage_of_another_model_holds_nothing_back(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Eski")
    fake = FakeEmbedding()
    await superuser_conn.execute(
        "UPDATE chunks SET embedding = $2::text::vector, embedding_model = 'old-model@768', is_active = true,"
        " expires_at = now() - interval '1 day' WHERE id = $1",
        content.chunk, literal(fake.vector("bir metin")),
    )
    assert await ProfileBuilder(app_db, fake).build(iid, content.bot)


async def test_another_models_profile_is_left_to_the_servers_that_use_it(app_db, superuser_conn) -> None:
    iid, _ = await new_institution(superuser_conn)
    content = await seed_content(superuser_conn, iid, "Karisik")
    fake = FakeEmbedding()
    vector = literal(fake.vector("bir metin"))
    await superuser_conn.execute(
        "UPDATE chunks SET embedding = $2::text::vector, embedding_model = 'old-model@768', is_active = true WHERE id = $1",
        content.chunk, vector,
    )
    await superuser_conn.execute(
        "UPDATE bots SET profile_embedding = $2::text::vector, profile_model = 'old-model@768', profile_version = content_version WHERE id = $1",
        content.bot, vector,
    )
    assert not await ProfileBuilder(app_db, fake).build(iid, content.bot)
    assert (await stored(superuser_conn, content.bot))[2] == "old-model@768"
    await superuser_conn.execute("UPDATE bots SET content_version = content_version + 1 WHERE id = $1", content.bot)
    assert not await ProfileBuilder(app_db, fake).build(iid, content.bot)
    assert await stored(superuser_conn, content.bot) == (None, None, None)  # it no longer follows the content
