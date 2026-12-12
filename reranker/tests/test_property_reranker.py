# covers: CON-031, RAG-040
"""Properties: any body is either a valid request or refused with a documented code."""

from __future__ import annotations

import json

from hypothesis import example, given
from hypothesis import strategies as st

from app.config import Settings
from app.protocol import BadRequest, parse_request

SETTINGS = Settings(secret="s" * 32)
CODES = {"too_large", "invalid_json", "invalid_shape", "invalid_query", "invalid_passages", "invalid_budget"}

json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=50),
    lambda inner: st.lists(inner, max_size=5) | st.dictionaries(st.text(max_size=10), inner, max_size=5),
    max_leaves=20,
)


@given(st.binary(max_size=2000) | json_values.map(lambda v: json.dumps(v).encode()))
@example(b'{"query": "q", "passages": ["p"]}')
@example(b"[" * 5000)
def test_any_body_is_valid_or_refused_with_a_code(raw: bytes) -> None:
    try:
        request = parse_request(raw, SETTINGS)
    except BadRequest as refused:
        assert refused.code in CODES
        return
    assert request.query.strip() and 1 <= len(request.passages) <= SETTINGS.max_passages
