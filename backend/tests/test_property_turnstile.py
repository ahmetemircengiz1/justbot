# covers: SEC-064, CON-031
"""Any verifier reply is an answer or a ProviderError; any origin parses to a host."""

from __future__ import annotations

import json

from hypothesis import given
from hypothesis import strategies as st

from app.providers.base import ProviderError
from app.providers.turnstile import TurnstileHumanCheck
from app.services.limits.human import _host_of

JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=20),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=12), inner, max_size=4),
    max_leaves=12,
)
REPLY = st.fixed_dictionaries(
    {},
    optional={
        "success": st.booleans() | JSON,
        "error-codes": st.lists(st.sampled_from(["timeout-or-duplicate", "invalid-input-response", "internal-error", "x"])) | JSON,
        "action": st.sampled_from(["a", "b"]) | JSON,
        "hostname": st.text(max_size=20) | JSON,
    },
)


@given(REPLY | JSON, st.binary(max_size=40))
def test_any_reply_is_an_answer_or_a_provider_error(payload, junk) -> None:
    adapter = TurnstileHumanCheck("s", lambda: None)  # type: ignore[arg-type,return-value]
    for raw in (json.dumps(payload).encode(), junk):
        try:
            result = adapter._result(raw, "a")
        except ProviderError:
            continue
        assert isinstance(result.ok, bool) and isinstance(result.hostname, str)
        assert not result.ok or (isinstance(payload, dict) and payload.get("success") is True and payload.get("action") == "a")


@given(st.text(max_size=60))
def test_any_origin_gives_a_host_without_scheme_or_path(origin) -> None:
    host = _host_of(origin)
    assert "://" not in host and "/" not in host
