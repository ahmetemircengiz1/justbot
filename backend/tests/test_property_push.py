# covers: ING-100, API-005
"""Properties of what a key pushes: any input is accepted or a 400, never another error."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from app.errors import ProblemError
from app.services.api_keys.idempotency import check_header, fingerprint
from app.services.content.ingest import needs_approval
from app.services.content.push import FUTURE_SLACK, OLDEST_DATE, check_external_id, check_published_at, page_bytes

NOW = datetime(2026, 12, 20, tzinfo=UTC)
zones = st.integers(-1439, 1439).map(lambda m: timezone(timedelta(minutes=m)))


def accepted(check, *args):
    try:
        return check(*args)
    except ProblemError as error:
        assert error.status == 400
        return None


@given(st.one_of(st.text(max_size=210), st.from_regex(r"[A-Za-z0-9._:~-]{1,201}", fullmatch=True)))
@example("..")
@example("a\n")
def test_an_accepted_external_id_is_one_path_segment(value) -> None:
    if accepted(check_external_id, value) is not None:
        assert quote(value, safe="~:") == value and value not in (".", "..") and len(value) <= 200


@given(st.datetimes(timezones=zones))
@example(datetime.max.replace(tzinfo=timezone(timedelta(hours=-12))))
@example(datetime.min.replace(tzinfo=timezone(timedelta(hours=12))))
def test_an_accepted_date_is_in_range_and_the_same_moment(value) -> None:
    moment = accepted(check_published_at, value, NOW)
    if moment is not None:
        assert moment == value and OLDEST_DATE <= moment <= NOW + FUTURE_SLACK


def test_a_date_without_a_zone_is_refused() -> None:
    with pytest.raises(ProblemError):
        check_published_at(datetime(2026, 1, 1), NOW)


@given(st.text(alphabet=st.characters(), max_size=50))
@example("\ud800")
@example("a\x00")
def test_an_accepted_page_keeps_its_text(text) -> None:
    data = accepted(page_bytes, text)
    assert data is None or data.decode("utf-8") == text


@given(st.text(max_size=260))
def test_an_idempotency_header_is_visible_ascii_or_refused(value) -> None:
    if accepted(check_header, value) is not None:
        assert value.isascii() and value.isprintable() and " " not in value


@given(st.lists(st.one_of(st.text(alphabet=st.characters()), st.none(), st.integers())), st.lists(st.text()))
def test_different_requests_have_different_fingerprints(one, other) -> None:
    same = [str(p) for p in one] == other
    assert (fingerprint(*one) == fingerprint(*other)) == same


@given(st.sampled_from(["file", "note"]))
def test_only_what_a_machine_brought_waits(kind) -> None:
    assert not needs_approval(kind, None) and needs_approval(kind, "id")
    assert needs_approval("push", None) and needs_approval("crawl_section", None)
