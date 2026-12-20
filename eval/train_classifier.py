"""Train the question classifier (RAG-080) from the golden set's class labels.

    python -m eval.train_classifier --set eval/sets/golden/dev/*.jsonl --version clf-v1

Reads the dev part only: a path in a locked set is refused before it is opened (EVL-005). It
embeds each question once with the configured provider, so with a paid one it costs money: it
says how many tokens and asks at the terminal first (CON-041). Follow-ups are left out (the
pipeline classifies their standalone form); attacks (i6) are no golden questions at all.

The report's accuracy is cross-validated with every variant of a question in the same fold; the
written file is trained on all of them.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from collections.abc import Awaitable, Callable, Sequence
from operator import mul
from pathlib import Path

from app.services.rag.classify import LEARNED_CLASSES, POLICY_DIR, QuestionClassifier, RoutingFileError, _path, softmax
from app.services.rag.query import prepare_query

from eval import golden
from eval.run import ask_in_terminal

EPOCHS = 300
RATE = 5.0  # unit vectors: each coordinate is small, so the steps are large
DECAY = 1e-4
FOLDS = 5
MIN_PER_CLASS = 5

Example = tuple[str, str, Sequence[float]]  # root id, class, vector


class TrainingError(ValueError):
    pass


def trainable(items: Sequence[golden.GoldenItem]) -> list[golden.GoldenItem]:
    return [i for i in items if i.class_i in LEARNED_CLASSES and not i.turns]


def fit(
    examples: Sequence[Example], *, version: str, model: str, epochs: int = EPOCHS, rate: float = RATE, decay: float = DECAY
) -> QuestionClassifier:
    """Full-batch gradient descent from zero: the same examples give the same weights. Each class
    weighs the same in all, however many questions it has."""
    classes = tuple(c for c in LEARNED_CLASSES if any(e[1] == c for e in examples))
    if len(classes) < 2:
        raise TrainingError("at least two classes are needed")
    size = len(examples[0][2])
    if any(len(e[2]) != size for e in examples):
        raise TrainingError("vectors of different sizes")
    counts = {c: sum(1 for e in examples if e[1] == c) for c in classes}
    weights, bias = [[0.0] * size for _ in classes], [0.0] * len(classes)
    for _ in range(epochs):
        steps, shifts = [[0.0] * size for _ in classes], [0.0] * len(classes)
        for _, label, vector in examples:
            shares = softmax([sum(map(mul, w, vector)) + b for w, b in zip(weights, bias, strict=True)])
            importance = 1.0 / (len(classes) * counts[label])
            for k, name in enumerate(classes):
                error = (shares[k] - (1.0 if name == label else 0.0)) * importance
                shifts[k] += error
                steps[k] = [s + error * v for s, v in zip(steps[k], vector, strict=True)]
        for k in range(len(classes)):
            weights[k] = [w - rate * (g + decay * w) for w, g in zip(weights[k], steps[k], strict=True)]
            bias[k] -= rate * shifts[k]
    rounded = tuple(tuple(round(w, 6) for w in row) for row in weights)
    return QuestionClassifier(version, model, classes, rounded, tuple(round(b, 6) for b in bias))


def folds(roots: Sequence[str], count: int) -> dict[str, int]:
    """A fold per question, its variants with it, in an order that does not depend on the file's."""
    return {root: n % count for n, root in enumerate(sorted(set(roots), key=golden._digest))}


def cross_validate(examples: Sequence[Example], *, count: int = FOLDS, epochs: int = EPOCHS) -> float | None:
    """The share of held-out questions given their class; None when there are too few to tell."""
    fold = folds([e[0] for e in examples], count)
    right = total = 0
    for held in range(count):
        train = [e for e in examples if fold[e[0]] != held]
        test = [e for e in examples if fold[e[0]] == held]
        if not test or len({e[1] for e in train}) < 2:
            continue
        model = fit(train, version="cv", model="cv", epochs=epochs)
        for _, label, vector in test:
            found = model.predict(vector)
            total += 1
            right += found is not None and found.query_class == label
    return right / total if total else None


def train(examples: Sequence[Example], *, version: str, model: str) -> tuple[QuestionClassifier, dict[str, object]]:
    counts = {c: sum(1 for e in examples if e[1] == c) for c in LEARNED_CLASSES}
    few = [c for c, n in counts.items() if n < MIN_PER_CLASS]
    if few:
        raise TrainingError(f"at least {MIN_PER_CLASS} questions per class are needed; too few of {', '.join(few)}")
    return fit(examples, version=version, model=model), {"questions": counts, "cross_validated_accuracy": cross_validate(examples)}


Embed = Callable[[list[str]], Awaitable[list[Sequence[float]]]]


def _provider() -> tuple[Embed, str, bool]:
    from app.config import Settings
    from app.providers import build_embedding
    from app.providers.embedding import EmbeddingTask
    from app.providers.fakes import FakeEmbedding
    from app.services.content.embedding import embedding_label

    provider = build_embedding(Settings())

    async def embed(texts: list[str]) -> list[Sequence[float]]:
        found: list[Sequence[float]] = []
        for start in range(0, len(texts), 50):
            found += await provider.embed(texts[start : start + 50], EmbeddingTask.QUERY)
        return found

    return embed, embedding_label(provider), type(provider) is FakeEmbedding


def main(
    argv: Sequence[str] | None = None,
    *,
    confirm: Callable[[str], bool] = ask_in_terminal,
    provider: Callable[[], tuple[Embed, str, bool]] = _provider,
    directory: Path = POLICY_DIR,
) -> int:
    parser = argparse.ArgumentParser(description="Train the question classifier from the dev golden set.")
    parser.add_argument("--set", nargs="+", required=True, type=Path, help="golden set files (dev only)")
    parser.add_argument("--version", required=True, help="the new file's name, such as clf-v1")
    args = parser.parse_args(argv)
    try:
        target = _path("question_classifier", args.version, directory)
        if target.exists():
            raise TrainingError(f"{target.name} exists: a version is never written twice")
        items = trainable(golden.load(args.set))
        if not items:
            raise TrainingError("no question to train on")
        texts = [prepare_query(i.question, default_language=i.lang).text for i in items]
        embed, label, free = provider()
        tokens = math.ceil(sum(len(t) for t in texts) / 3)
        if not free and not confirm(f"Embed {len(texts)} questions with {label}, about {tokens} paid tokens?"):
            print("not trained", file=sys.stderr)
            return 1
        vectors = asyncio.run(embed(texts))
        examples = [(i.root, i.class_i, v) for i, v in zip(items, vectors, strict=True)]
        found, report = train(examples, version=args.version, model=label)
    except (golden.GoldenError, golden.LockedSetError, TrainingError, RoutingFileError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    with target.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(found.to_json(), file)
        file.write("\n")
    print(json.dumps({"file": target.name, **report}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
