# covers: SEC-044
"""Property tests for the TOTP input handling: no exceptions, normalization idempotent."""

from __future__ import annotations

import uuid

from hypothesis import example, given
from hypothesis import strategies as st

from app.services.auth import totp

SECRET = bytes(range(20))
BOX = totp.SecretBox(bytes(range(32)))
USER = uuid.UUID(int=7)


@given(st.text(max_size=12), st.floats(min_value=0, max_value=4e9, allow_nan=False))
@example("0" * 6, 0.0)
def test_matching_step_never_raises(code: str, now: float) -> None:
    step = totp.matching_step(SECRET, code, now)
    assert step is None or (abs(step - totp.step_at(now)) <= totp.DRIFT_STEPS and totp.hotp(SECRET, step) == code)


@given(st.integers(min_value=0, max_value=2**40))
def test_every_current_code_matches_its_own_step(step: int) -> None:
    now = step * totp.STEP_SECONDS + 15
    assert totp.matching_step(SECRET, totp.hotp(SECRET, step), now) == step


@given(st.text(max_size=40))
def test_recovery_normalization_is_idempotent_and_safe(code: str) -> None:
    normalized = totp.normalize_recovery_code(code)
    if normalized is not None:
        assert totp.normalize_recovery_code(normalized) == normalized
        assert totp.recovery_code_hash(bytes(32), code) == totp.recovery_code_hash(bytes(32), normalized)


@given(st.binary(max_size=128))
def test_secret_box_open_never_raises(blob: bytes) -> None:
    assert BOX.open(USER, blob) is None


@given(st.binary(min_size=1, max_size=64))
def test_secret_box_round_trips(secret: bytes) -> None:
    assert BOX.open(USER, BOX.seal(USER, secret)) == secret
