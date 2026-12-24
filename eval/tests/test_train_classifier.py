# covers: RAG-080, EVL-005, CON-041
"""Training the question classifier: dev questions only, reproducible, never paid for unasked."""

from __future__ import annotations

import json
import math

import pytest
from app.services.rag.classify import LEARNED_CLASSES, load_classifier

from eval import golden, train_classifier as tc


def item(n: int, class_i: str, **changes) -> dict[str, object]:
    return {
        "id": f"{class_i}-{n}", "bot": "kutuphane", "lang": "tr", "class_i": class_i, "question": f"{class_i} soru {n}",
        "answerable": False, "origin": "manual", **changes,
    }


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return path


def vector(text: str) -> list[float]:
    """Each class has its own direction, with a little of the question's own."""
    raw = [0.0] * 8
    raw[LEARNED_CLASSES.index(text[:2])] = 1.0
    raw[5 + len(text) % 3] += 0.2
    size = math.sqrt(sum(v * v for v in raw))
    return [v / size for v in raw]


class Provider:
    def __init__(self, free: bool = True) -> None:
        self.free, self.texts = free, []

    def __call__(self):
        async def embed(texts):
            self.texts += texts
            return [vector(t) for t in texts]

        return embed, "fake@8", self.free


ROWS = [item(n, c) for c in LEARNED_CLASSES for n in range(6)]


def run(tmp_path, rows=ROWS, *, path="dev/a.jsonl", provider=None, confirm=lambda _: False, version="clf-v1"):
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    source = write(tmp_path / path, rows)
    provider = provider or Provider()
    return tc.main(["--set", str(source), "--version", version], provider=provider, confirm=confirm, directory=out), out, provider


def test_a_trained_file_is_read_back_and_names_the_classes(tmp_path, capsys) -> None:
    code, out, _ = run(tmp_path)
    assert code == 0
    found = load_classifier("clf-v1", "fake@8", out)
    assert found is not None and all(found.predict(vector(f"{c} yeni")).query_class == c for c in LEARNED_CLASSES)
    report = json.loads(capsys.readouterr().out)
    assert report["cross_validated_accuracy"] == 1.0 and report["questions"]["i1"] == 6


def test_the_locked_set_is_refused_before_anything_is_embedded(tmp_path, capsys) -> None:
    code, out, provider = run(tmp_path, path="locked/a.jsonl")
    assert code == 2 and provider.texts == [] and list(out.iterdir()) == []


def test_a_paid_provider_is_asked_about_first(tmp_path) -> None:
    code, out, provider = run(tmp_path, provider=Provider(free=False))
    assert code == 1 and provider.texts == [] and list(out.iterdir()) == []
    assert run(tmp_path, provider=Provider(free=False), confirm=lambda _: True)[0] == 0


def test_follow_ups_are_left_out(tmp_path) -> None:
    rows = [*ROWS, item(99, "i1", turns=["Merhaba"])]
    _, _, provider = run(tmp_path, rows)
    assert len(provider.texts) == len(ROWS)


def test_too_few_questions_and_a_used_version_are_errors(tmp_path) -> None:
    assert run(tmp_path, ROWS[:-3])[0] == 2
    assert run(tmp_path)[0] == 0
    assert run(tmp_path)[0] == 2  # clf-v1 is never written twice


def test_the_same_examples_give_the_same_weights() -> None:
    examples = [(str(r["id"]), str(r["class_i"]), vector(str(r["question"]))) for r in ROWS]
    assert tc.fit(examples, version="a", model="m", epochs=20) == tc.fit(examples, version="a", model="m", epochs=20)


def test_a_question_and_its_variants_share_a_fold() -> None:
    roots = [f"q{n}" for n in range(20)] * 2
    fold = tc.folds(roots, 5)
    assert len(fold) == 20 and set(fold.values()) == set(range(5)) and fold == tc.folds(list(reversed(roots)), 5)
    assert golden._digest("q1") == golden._digest("q1")


def test_the_configured_provider_is_free_only_when_it_is_the_fake_one(monkeypatch) -> None:
    import app.providers as providers
    from app.providers.fakes import FakeEmbedding

    monkeypatch.setattr("app.config.Settings", lambda: None)
    monkeypatch.setattr(providers, "build_embedding", lambda _: FakeEmbedding())
    assert tc._provider()[2] is True

    class Paid(FakeEmbedding):
        pass

    monkeypatch.setattr(providers, "build_embedding", lambda _: Paid())
    assert tc._provider()[2] is False
