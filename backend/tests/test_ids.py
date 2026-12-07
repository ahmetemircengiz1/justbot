# covers: Spec 01 §5 (identifiers)

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.ids import PLATFORM_INSTITUTION_ID, is_public_id, public_id, uuid7


def test_uuid7_version_variant_and_order() -> None:
    values = [uuid7() for _ in range(200)]
    assert all(v.version == 7 and v.variant == "specified in RFC 4122" for v in values)
    assert [v.int >> 80 for v in values] == sorted(v.int >> 80 for v in values)
    assert len(set(values)) == len(values)


def test_public_id_shape() -> None:
    value = public_id("bot")
    assert is_public_id(value, "bot") and not is_public_id(value, "wdg")


def test_unknown_prefix_rejected() -> None:
    with pytest.raises(ValueError):
        public_id("nope")


def test_platform_id_is_fixed() -> None:
    assert str(PLATFORM_INSTITUTION_ID) == "00000000-0000-7000-8000-000000000001"


@given(st.text(max_size=80), st.sampled_from(["bot", "wdg", "inst"]))
def test_is_public_id_never_raises(value: str, prefix: str) -> None:
    assert is_public_id(value, prefix) in (True, False)
