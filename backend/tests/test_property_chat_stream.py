"""Property tests of the chat stream's SSE framing and its event helpers (RAG-130)."""

# covers: RAG-130

from __future__ import annotations

import json

from hypothesis import given
from hypothesis import strategies as st

from app.routers.chat_public import frame
from app.services.chat.service import StreamEvent

json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=8), inner, max_size=4),
    max_leaves=12,
)


@given(name=st.sampled_from(["meta", "notice", "delta", "replace", "citations", "done", "error"]), data=json_values)
def test_one_event_is_one_frame_whatever_its_data(name, data) -> None:
    out = frame(StreamEvent(name, data))
    assert out.endswith(b"\n\n") and out.count(b"\n\n") == 1  # no text can end a frame early
    lines = out[:-2].split(b"\n")
    assert lines[0] == f"event: {name}".encode() and len(lines) == 2
    assert lines[1].startswith(b"data: ")
    assert json.loads(lines[1][len(b"data: "):]) == data  # a round trip


@given(text=st.text())
def test_any_text_round_trips_through_a_delta(text) -> None:
    out = frame(StreamEvent("delta", {"text": text}))
    assert json.loads(out.split(b"data: ", 1)[1][:-2])["text"] == text
