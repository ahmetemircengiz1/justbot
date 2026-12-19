# covers: SEC-063, CON-031
"""Properties of the quota budgets and estimates: any bot setting, zone or time."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from app.providers.llm import GenerationConfig, LLMMessage, LLMRequest
from app.services.limits.quota import QuotaScope, QuotaSettings, budgets_for, estimate_llm, text_tokens

ANY = st.none() | st.booleans() | st.integers(-10**12, 10**12) | st.floats(allow_nan=True) | st.text(max_size=8)
ZONES = st.sampled_from(["Europe/Istanbul", "UTC", "America/New_York", "Pacific/Chatham", "", "Not/AZone", "A" * 300])
TIMES = st.datetimes(min_value=datetime(2000, 1, 1), max_value=datetime(2100, 1, 1), timezones=st.just(UTC))


@given(own=ANY, row=ANY, zone=ZONES, now=TIMES, cap=st.integers(1, 10**9), default=st.integers(1, 10**9))
def test_budgets_stay_within_their_caps_and_end_after_now(own, row, zone, now, cap, default) -> None:
    settings = QuotaSettings(10**9, 10**8, default, cap, 80, zone)
    scope = QuotaScope("i", "b", institution_monthly=row if isinstance(row, int) else 0, bot_settings={"daily_token_budget": own})
    platform, institution, bot = budgets_for(scope, settings, now)
    assert 1 <= bot.limit <= cap and institution.limit >= 1
    for b in (platform, institution, bot):
        assert now < b.period_end <= now + timedelta(days=32) and 0 <= b.warn_at <= b.limit
    assert platform.period_end == bot.period_end <= institution.period_end


@given(st.lists(st.text(max_size=200), max_size=5), st.integers(1, 8192))
def test_an_estimate_is_never_below_the_output_ceiling(texts, max_out) -> None:
    request = LLMRequest(system="".join(texts), messages=(LLMMessage("user", "q"),), config=GenerationConfig(max_output_tokens=max_out))
    assert estimate_llm(request) > max_out and text_tokens(texts) >= 1


@given(st.integers(min_value=0, max_value=10**9), st.sampled_from(["", "gate"]))
def test_a_bot_bucket_of_its_own_never_shares_the_chats_day(limit: int, bucket: str) -> None:
    settings = QuotaSettings(10**9, 10**8, 1_000_000, 10_000_000, 80, "Europe/Istanbul")
    now = datetime(2026, 12, 19, 12, tzinfo=UTC)
    chat = budgets_for(QuotaScope("i", "b", bot_settings={"daily_token_budget": 5}), settings, now)[2]
    own = budgets_for(QuotaScope("i", "b", bot_bucket=bucket, bot_daily=limit), settings, now)[2]
    assert (own.key == chat.key) == (bucket == "")
    assert own.limit == (limit if limit > 0 else 1_000_000)  # no own limit: the default chat day
