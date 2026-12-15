"""Property tests of the chat helpers' input handling (#96)."""

# covers: SEC-002

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from app.services.chat.helpers import CITATION_ID

ALNUM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
message_ids = st.text(alphabet=ALNUM, min_size=22, max_size=22).map(lambda s: "msg_" + s)


@given(message=message_ids, n=st.integers(1, 99))
def test_a_citation_id_round_trips(message, n) -> None:
    match = CITATION_ID.fullmatch(f"{message}.{n}")
    assert match is not None and match.group(1) == message and int(match.group(2)) == n


@given(text=st.text(max_size=60))
def test_anything_else_is_no_citation_id(text) -> None:
    match = CITATION_ID.fullmatch(text)
    if match is not None:  # only the exact shape: an answer's id and a place from 1 to 99
        message, n = match.group(1), match.group(2)
        assert text == f"{message}.{n}" and 1 <= int(n) <= 99 and not n.startswith("0")
        assert message.startswith("msg_") and len(message) == 26 and message[4:].isascii() and message[4:].isalnum()


@given(message=message_ids, tail=st.sampled_from([".0", ".100", ".01", "", ".1\n", ". 1", ".-1"]))
def test_near_misses_are_refused(message, tail) -> None:
    assert CITATION_ID.fullmatch(message + tail) is None
