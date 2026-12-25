# covers: OPS-080, OPS-081
"""Properties of the usage report's helpers: the previous month is always whole and just before,
a summary mail is written for any figures, and the cost per question never exceeds the cost."""

from __future__ import annotations

from datetime import date, timedelta

from hypothesis import given
from hypothesis import strategies as st

from app.i18n.mail import usage_report_message
from app.services.usage.daily import MonthTotals, previous_period
from app.services.usage.report import UsageFigures

counts = st.integers(min_value=0, max_value=10**12)
costs = st.none() | counts


@given(st.dates(min_value=date(2001, 1, 1), max_value=date(9999, 12, 31)))
def test_the_previous_period_is_the_whole_month_before(today: date) -> None:
    label, first, last = previous_period(today)
    assert first.day == 1 and last + timedelta(days=1) == today.replace(day=1)
    assert first.year == last.year and first.month == last.month
    assert label == f"{first.year:04d}-{first.month:02d}"


@given(
    st.text(min_size=1, max_size=200),
    st.builds(MonthTotals, counts, counts, counts, counts, counts, counts, counts, costs),
)
def test_a_summary_mail_is_written_for_any_figures(name: str, totals: MonthTotals) -> None:
    mail = usage_report_message(to="owner@example.edu.tr", institution_name=name, period="2026-12", totals=totals)
    assert mail.tag == "usage_report" and "2026-12" in mail.subject
    assert str(totals.questions) in mail.text


@given(counts, costs)
def test_the_cost_per_question_never_exceeds_the_cost(questions: int, cost: int | None) -> None:
    figures = UsageFigures(questions, 0, 0, 0, 0, 0, 0, 0, cost)
    per = figures.cost_per_question_micro_usd
    if cost is None or questions == 0:
        assert per is None
    else:
        assert per is not None and 0 <= per <= cost
