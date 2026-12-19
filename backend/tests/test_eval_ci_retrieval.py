# covers: EVL-030, RAG-030
"""The ranks the CI evaluation measures retrieval from (Spec 06 section 5): the deterministic
Turkish retrieval set, searched with the fake embedding, each question's expected passage ranked
among the candidates. With `JUSTBOT_EVAL_CI_RANKS` set, the ranks are written there for
`python -m eval.ci`; without it the test still checks them."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import Database
from app.providers.fakes import FakeEmbedding
from app.services.rag.query import prepare_query
from app.services.rag.retrieval import HybridSearcher
from app.services.content.vocabulary import rebuild_vocabulary
from tests.retrieval_set import CORPUS, QUESTIONS
from tests.test_retrieval_turkish import _institution, seed_bot

pytestmark = [pytest.mark.db]

RANKS_ENV = "JUSTBOT_EVAL_CI_RANKS"
# Chunk ids from the passage key: ties are broken by id, and the committed baseline must equal
# every run exactly.
NAMESPACE = uuid.UUID("6b1f0a52-3c0e-4c55-9d43-0e5a1e7c1301")


def chunk_id(key: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, key)


@pytest.fixture
async def exact_db(pg):
    """The application role without index scans: the vector arm reads every chunk instead of
    the approximate HNSW graph, whose shape depends on what earlier tests inserted, so the
    ranks are the same in any test order."""
    engine = create_async_engine(
        pg.app_url, pool_size=2, max_overflow=0, connect_args={"server_settings": {"enable_indexscan": "off"}}
    )
    yield Database(engine=engine, sessions=async_sessionmaker(engine, expire_on_commit=False))
    await engine.dispose()


async def ranks(app_db, superuser_conn) -> list[dict[str, object]]:
    async with app_db.engine.connect() as conn:
        assert (await conn.execute(text("SHOW enable_indexscan"))).scalar_one() == "off"
    iid = await _institution(superuser_conn)
    bot, ids = await seed_bot(superuser_conn, iid, CORPUS, chunk_ids=chunk_id)
    assert await rebuild_vocabulary(app_db, iid, bot)
    searcher = HybridSearcher(app_db, FakeEmbedding())
    rows = []
    for question, key, kind in QUESTIONS:
        result = await searcher.search(iid, bot, prepare_query(question))
        assert result.flags == [], result.flags  # both arms answered: a degraded search is not measured
        found = [c.chunk_id for c in result.candidates]
        rows.append({"kind": kind, "rank": found.index(ids[key]) + 1 if ids[key] in found else None})
    return rows


async def test_the_retrieval_ranks_of_the_ci_evaluation(exact_db, superuser_conn) -> None:
    rows = await ranks(exact_db, superuser_conn)
    assert len(rows) == len(QUESTIONS) == 50
    # The acceptance of RAG-030 holds on these ranks too: they are the same search.
    assert sum(1 for r in rows if r["rank"] is not None and r["rank"] <= 20) >= 0.95 * len(rows)
    if path := os.environ.get(RANKS_ENV):
        Path(path).write_text(json.dumps({"version": 1, "ranks": rows}, indent=1) + "\n", encoding="utf-8", newline="\n")


async def test_equal_vector_distances_are_ordered_by_id(exact_db, superuser_conn) -> None:
    """Two passages with the same text sit at the same distance: the vector arm orders them by
    id, so the tie ranks the same on every run (heap order is not stable across test orders)."""
    iid = await _institution(superuser_conn)
    twin = ("Harç", "Harç ücreti her dönem başında yatırılır.")
    keys = [f"twin{n}" for n in range(4)]
    bot, ids = await seed_bot(superuser_conn, iid, dict.fromkeys(keys, twin), chunk_ids=chunk_id)
    searcher = HybridSearcher(exact_db, FakeEmbedding())
    rows = await searcher._vector(iid, bot, list(FakeEmbedding().vector("Harç ücreti")))
    assert [row.id for row in rows] == sorted(ids[k] for k in keys)
    assert len({row.distance for row in rows}) == 1
