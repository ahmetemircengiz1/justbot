# covers: SEC-030, SEC-132
"""Property tests of the institution settings' checks (#113): any input is either accepted in a
form the database and the masking both take, or refused with the documented problem."""

from __future__ import annotations

import re
from datetime import timedelta

from hypothesis import example, given
from hypothesis import strategies as st

from app.errors import ProblemError
from app.services.identity.settings import MAX_RETENTION_DAYS, checked_days, checked_format, retention
from app.services.privacy import pii

DB_CHECK = re.compile(r"[#A-Za-z0-9./-]{1,32}")  # ck_institutions_student_number_format
TEMPLATE = st.text(alphabet="#A0123456789./-xyzQ", max_size=40)


@given(st.one_of(st.none(), st.text(max_size=80), TEMPLATE))
@example("20######")
@example("  20######\n")
@example("")
@example("#####")
@example("İ######")
@example("20######" + "#" * 25)
def test_a_format_is_stored_only_when_the_masking_and_the_table_take_it(value) -> None:
    try:
        stored = checked_format(value)
    except ProblemError as refused:
        assert refused.status == 422 and refused.code == "invalid_student_number_format"
        return
    if stored is None:
        assert value is None or not value.strip()
        return
    assert stored == value.strip()
    assert DB_CHECK.fullmatch(stored) and stored.count("#") >= 6
    pii.compile_student_format(stored)  # does not raise
    assert checked_format(stored) == stored  # idempotent


@given(st.one_of(st.integers(), st.booleans()))
def test_a_period_outside_one_to_ninety_days_is_refused(value) -> None:
    try:
        days = checked_days(value)
    except ProblemError as refused:
        assert refused.code == "invalid_retention_days"
        assert isinstance(value, bool) or not 1 <= value <= MAX_RETENTION_DAYS
        return
    assert not isinstance(value, bool) and 1 <= days <= MAX_RETENTION_DAYS


@given(st.integers(min_value=-10_000, max_value=10_000))
def test_a_lifetime_never_exceeds_the_platform_ceiling(days) -> None:
    life = retention(days)
    assert timedelta(days=1) <= life <= timedelta(days=MAX_RETENTION_DAYS)
