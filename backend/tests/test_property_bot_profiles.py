# covers: RAG-110
"""Properties of the profile's mean: unit length, order-free, never a non-finite number."""

from __future__ import annotations

import math

from hypothesis import given
from hypothesis import strategies as st

from app.providers.embedding import l2_normalize
from app.services.routing.profiles import combine, profile_texts

component = st.floats(min_value=-1, max_value=1, allow_nan=False).map(lambda v: 0.0 if abs(v) < 1e-6 else v)
unit = st.lists(component, min_size=4, max_size=4).filter(any).map(l2_normalize)


@given(st.lists(unit, min_size=0, max_size=9), st.randoms())
def test_the_mean_is_a_unit_vector_whatever_the_order(vectors, random) -> None:
    found = combine(vectors)
    shuffled = list(vectors)
    random.shuffle(shuffled)
    again = combine(shuffled)
    assert (found is None) == (again is None)
    if not vectors:
        assert found is None
    if found is not None:
        assert all(math.isfinite(v) for v in found)
        assert math.isclose(math.fsum(v * v for v in found), 1.0, abs_tol=1e-9)
        assert all(math.isclose(a, b, abs_tol=1e-6) for a, b in zip(found, again, strict=True))


@given(unit)
def test_one_vector_is_its_own_mean_and_opposites_have_none(vector) -> None:
    assert all(math.isclose(a, b, abs_tol=1e-9) for a, b in zip(combine([vector]), vector, strict=True))
    assert combine([vector, [-v for v in vector]]) is None


@given(st.text(max_size=40), st.lists(st.text(max_size=20), max_size=8))
def test_blank_texts_are_never_embedded(description, questions) -> None:
    shown, kept = profile_texts(description, questions)
    assert shown is None or shown.strip() == shown != ""
    assert all(q.strip() == q != "" for q in kept)
