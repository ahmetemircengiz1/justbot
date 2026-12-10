# covers: SEC-070, CON-031
"""Property tests for object keys and the streaming digest: no key escapes its institution's folder."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from app.providers.local_object_store import LocalObjectStore
from app.providers.object_store import KEY, Digest, ObjectKeyError, ObjectNotFound, ObjectTooLarge, check_key

A = uuid.UUID("0193a8a0-0000-7000-8000-00000000000a")
HEX = "0123456789abcdef"
# Text near the key shape: separators, dots, drive letters and hex, plus arbitrary text.
NEAR_KEYS = st.one_of(
    st.text(max_size=120),
    st.text(alphabet=HEX + "-./" + chr(92) + ":%" + chr(0), max_size=90),
    st.builds(lambda tail: f"{A}/{tail}", st.text(alphabet=HEX + "./" + chr(92) + "-", max_size=40)),
)


@given(NEAR_KEYS)
@example(f"{A}/" + "0" * 32)
@example(f"{A}/../" + "0" * 32)
@example("..")
def test_a_key_is_refused_or_has_the_exact_shape_of_this_institution(key: str) -> None:
    try:
        institution, name = check_key(key, A)
    except ObjectKeyError:
        return
    assert KEY.fullmatch(key)
    assert institution == str(A) and len(name) == 32 and set(name) <= set(HEX)


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(NEAR_KEYS)
@example(f"{A}/" + "0" * 32)
def test_no_key_resolves_outside_the_institution_folder(tmp_path: Path, key: str) -> None:
    store = LocalObjectStore(tmp_path)
    try:
        path = store._path(key, A)
    except (ObjectKeyError, ObjectNotFound):
        return
    folder = (tmp_path / str(A)).resolve()
    assert path.resolve().parent == folder


@given(st.lists(st.binary(max_size=64), max_size=12), st.integers(0, 400))
def test_the_digest_refuses_exactly_when_the_cap_is_passed(chunks: list[bytes], cap: int) -> None:
    digest = Digest(cap)
    total = 0
    for chunk in chunks:
        total += len(chunk)
        if total > cap:
            with pytest.raises(ObjectTooLarge):
                digest.add(chunk)
            return
        digest.add(chunk)
    assert digest.size == total
    assert digest.hexdigest == hashlib.sha256(b"".join(chunks)).hexdigest()
