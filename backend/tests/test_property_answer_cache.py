# covers: RAG-070
"""usable_vector accepts only vectors the cache can compare, and never raises."""

from __future__ import annotations

import math

from hypothesis import given
from hypothesis import strategies as st

from app.services.rag.cache import may_cache, usable_vector

floats = st.floats(allow_nan=True, allow_infinity=True, width=32)


@given(st.lists(floats, min_size=0, max_size=800) | st.lists(floats, min_size=768, max_size=768))
def test_a_usable_vector_has_the_dimension_finite_values_and_a_direction(vector) -> None:
    values = usable_vector(vector)
    if values is not None:
        assert len(values) == 768 and all(math.isfinite(v) for v in values) and any(values)


@given(st.booleans(), st.booleans(), st.booleans(), st.booleans(), st.booleans())
def test_any_single_concern_keeps_an_answer_out(refused, grounded, truncated, pii, history) -> None:
    allowed = may_cache(refused=refused, grounded=grounded, truncated=truncated, pii_found=pii, depends_on_history=history)
    assert allowed == (grounded and not (refused or truncated or pii or history))
