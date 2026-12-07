# covers: SEC-042, CON-031
"""Property tests for the password policy, normalization and verify."""

from __future__ import annotations

import asyncio
import hashlib

from hypothesis import example, given, settings
from hypothesis import strategies as st

from app.services.auth.passwords import (
    BREACHED_DIGEST_BYTES,
    PasswordPolicyError,
    PasswordService,
    check_policy,
    normalize_for_breach_check,
)
from tests.test_passwords import LONE_SURROGATE, _build_script, fast_settings


@given(st.text(alphabet=st.characters(exclude_categories=("Cs",)), max_size=40))
@example("İSTANBUL")
@example("ﬁle")  # NFKC ligature
def test_build_script_and_service_normalize_identically(value: str) -> None:
    script = _build_script()
    service_digest = hashlib.sha256(normalize_for_breach_check(value).encode("utf-8")).digest()[:BREACHED_DIGEST_BYTES]
    assert script.digest(value) == service_digest


@given(st.text(max_size=200))
@example(LONE_SURROGATE)
def test_policy_never_raises_anything_but_policy_errors(value: str) -> None:
    try:
        check_policy(value)
    except PasswordPolicyError:
        pass


@settings(max_examples=10, deadline=None)
@given(st.text(min_size=1, max_size=300))
@example("\x80")  # found by Hypothesis: a non-ASCII stored hash raised UnicodeEncodeError
@example(LONE_SURROGATE)
def test_verify_never_raises_on_arbitrary_input(value: str) -> None:
    svc = PasswordService.from_settings(fast_settings())
    try:
        assert asyncio.run(svc.verify(value, value)) is False
    finally:
        svc.close()
