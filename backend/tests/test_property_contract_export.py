# covers: SEC-135, CON-031
"""Property test for the owners' export stream: whatever a stored row holds (masked text with
newlines, quotes, any Unicode), each row is exactly one JSON line that reads back unchanged."""

from __future__ import annotations

import asyncio
import json

from hypothesis import example, given
from hypothesis import strategies as st

from app.routers.panel_export import _jsonl

VALUES = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**53), 2**53) | st.text(max_size=40),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=10), inner, max_size=4),
    max_leaves=12,
)
ROWS = st.lists(st.dictionaries(st.text(max_size=12), VALUES, max_size=6), max_size=8)


@given(ROWS)
@example([{"text": "a\u2028b\u2029c\x85d\re\nf"}])
def test_every_row_is_one_line_that_reads_back(rows: list[dict]) -> None:
    async def collect() -> list[str]:
        async def source():
            for row in rows:
                yield row

        return [line async for line in _jsonl(source())]

    lines = asyncio.run(collect())
    assert len(lines) == len(rows)
    for line, row in zip(lines, rows, strict=True):
        # One line for any reader: Python's splitlines also breaks at U+2028, U+2029 and U+0085.
        assert line.endswith("\n") and len(line.splitlines()) == 1
        assert json.loads(line) == row
