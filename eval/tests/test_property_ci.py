"""Property tests for the CI evaluation's rank reader and retrieval metrics.

covers: EVL-030
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from eval import ci

kinds = st.sampled_from(["ascii", "typo", "inflection"])
ranks = st.lists(st.tuples(kinds, st.none() | st.integers(min_value=1, max_value=50)), min_size=1, max_size=40)


@given(ranks)
def test_retrieval_metrics_are_ordered_rates(rows: list[tuple[str, int | None]]) -> None:
    m = ci.retrieval_metrics(rows)
    assert 0 <= m["quality.retrieval.recall_at_6"] <= m["quality.retrieval.recall_at_20"] <= 1
    assert 0 <= m["quality.retrieval.mrr"] <= 1


@given(st.text(max_size=200) | st.builds(json.dumps, st.recursive(st.none() | st.integers() | st.text(max_size=5), lambda c: st.lists(c, max_size=3) | st.dictionaries(st.text(max_size=5), c, max_size=3), max_leaves=8)))
def test_any_rank_file_is_read_or_refused(text: str) -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "ranks.json"
        path.write_text(text, encoding="utf-8")
        try:
            rows = ci.read_ranks(path)
        except ci.CiError:
            return
        assert all(r is None or r >= 1 for _, r in rows)
