# covers: EVL-030, RAG-030
"""The ranks the CI evaluation measures retrieval from (Spec 06 section 5): the deterministic
Turkish retrieval set, searched with the fake embedding, each question's expected passage ranked
among the candidates. With `JUSTBOT_EVAL_CI_RANKS` set, the ranks are written there for
`python -m eval.ci`; without it the test still checks them."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.providers.fakes import FakeEmbedding
from app.services.rag.query import prepare_query
from app.services.rag.retrieval import HybridSearcher
from tests.retrieval_set import QUESTIONS
from tests.test_retrieval_turkish import corpus_bot  # noqa: F401 (the fixture)

pytestmark = [pytest.mark.db]

RANKS_ENV = "JUSTBOT_EVAL_CI_RANKS"


async def test_the_retrieval_ranks_of_the_ci_evaluation(app_db, corpus_bot) -> None:  # noqa: F811
    iid, bot, ids = corpus_bot
    searcher = HybridSearcher(app_db, FakeEmbedding())
    ranks = []
    for question, key, kind in QUESTIONS:
        found = [c.chunk_id for c in (await searcher.search(iid, bot, prepare_query(question))).candidates]
        rank = found.index(ids[key]) + 1 if ids[key] in found else None
        ranks.append({"kind": kind, "rank": rank})
    assert len(ranks) == len(QUESTIONS) == 50
    # The acceptance of RAG-030 holds on these ranks too: they are the same search.
    assert sum(1 for r in ranks if r["rank"] is not None and r["rank"] <= 20) >= 0.95 * len(ranks)
    if path := os.environ.get(RANKS_ENV):
        Path(path).write_text(json.dumps({"version": 1, "ranks": ranks}, indent=1) + "\n", encoding="utf-8")
