# covers: RAG-040
"""Without the model: every (question, passage) pair is its own model run, unpadded, so a score
never depends on the other passages of the request (dynamic int8 scales per tensor)."""

from __future__ import annotations

from types import SimpleNamespace

from app.scorer import OnnxScorer


class Array:
    def __init__(self, rows, dtype=None) -> None:
        self.rows = rows
        self.shape = (len(rows), len(rows[0]))

    def all(self) -> bool:
        return all(all(row) for row in self.rows)


np = SimpleNamespace(array=Array, int64="int64")  # the image has numpy; the dev venv need not


class Tokenizer:
    def encode(self, query, passage):
        ids = list(range(len(query) + len(passage)))
        return SimpleNamespace(ids=ids, attention_mask=[1] * len(ids), type_ids=[0] * len(ids))


class Session:
    def __init__(self) -> None:
        self.shapes = []

    def run(self, _, feed):
        self.shapes.append(feed["input_ids"].shape)
        assert feed["attention_mask"].all()  # no padding anywhere
        return ([[float(feed["input_ids"].shape[1]) - 10]],)


def test_each_pair_is_one_unpadded_run() -> None:
    scorer = OnnxScorer.__new__(OnnxScorer)
    scorer._np, scorer._tokenizer, scorer._session, scorer._inputs = np, Tokenizer(), Session(), {"input_ids"}
    scores = scorer.score("q", ["a", "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "cc"])
    assert scorer._session.shapes == [(1, 2), (1, 45), (1, 3)]
    assert scores == [scorer.score("q", [p])[0] for p in ["a", "b" * 44, "cc"]]
