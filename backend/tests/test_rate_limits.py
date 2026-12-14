# covers: SEC-060, SEC-061, SEC-062, SEC-065, API-003, API-004
"""Tiered rate limits and the question allowance against real Redis, with a frozen clock."""

from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.services.limits import LimiterUnavailable
from app.services.limits.tiers import (
    IP_ALLOWANCE_FACTOR,
    AllowanceExhausted,
    AllowanceSettings,
    RateSettings,
    RequestScope,
    Tier,
    TieredLimiter,
    check_rate,
    request_tiers,
    spend_question,
    subject_key,
)
from app.errors import ProblemError
from tests.test_limits import FrozenClock

pytestmark = pytest.mark.redis

MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
RATES = RateSettings(
    global_per_minute=1000, institution_per_minute=100, bot_per_minute=50, widget_per_minute=20,
    api_key_per_minute=15, session_per_minute=3, ip_per_minute=5,
)


def uid() -> str:
    return secrets.token_hex(6)


def scope(**ids: str) -> RequestScope:
    # A unique, valid address: an unparsable one would share the "unknown" bucket across tests.
    return RequestScope(ip=ids.pop("ip", f"2001:db8:{secrets.randbelow(65535):x}:{secrets.randbelow(65535):x}::1"), **ids)


# --- tiers ---------------------------------------------------------------------------------------


async def test_a_full_tier_refuses_and_its_window_renews(redis_client) -> None:
    clock = FrozenClock()
    limiter = TieredLimiter(redis_client, clock)
    tiers = [Tier("session", uid(), 3, MINUTE)]
    decisions = []
    for _ in range(4):
        decisions.append(await limiter.hit(tiers))
        clock.advance(timedelta(seconds=10))
    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert decisions[-1].remaining == 0 and decisions[-1].reset_ms == 30_000  # the first hit leaves at 60 s
    clock.advance(timedelta(seconds=30))
    assert (await limiter.hit(tiers)).allowed


async def test_a_refusal_names_the_widest_full_tier_and_records_nothing(redis_client) -> None:
    clock = FrozenClock()
    limiter = TieredLimiter(redis_client, clock)
    bot, session, ip = uid(), uid(), uid()
    full_bot = [Tier("bot", bot, 1, MINUTE)]
    assert (await limiter.hit(full_bot)).allowed
    both = [Tier("bot", bot, 1, MINUTE), Tier("session", session, 2, MINUTE), Tier("ip", ip, 2, MINUTE)]
    refused = await limiter.hit(both)
    assert not refused.allowed and refused.tier == "bot"
    # Nothing was spent in the session or IP tier by the refused request.
    alone = [Tier("session", session, 2, MINUTE), Tier("ip", ip, 2, MINUTE)]
    assert [(await limiter.hit(alone)).allowed for _ in range(3)] == [True, True, False]


async def test_a_narrower_full_tier_leaves_the_wider_tiers_unspent(redis_client) -> None:
    limiter = TieredLimiter(redis_client, FrozenClock())
    bot, session = uid(), uid()
    assert (await limiter.hit([Tier("session", session, 1, MINUTE)])).allowed
    for _ in range(3):
        refused = await limiter.hit([Tier("bot", bot, 2, MINUTE), Tier("session", session, 1, MINUTE)])
        assert not refused.allowed and refused.tier == "session"
    assert [(await limiter.hit([Tier("bot", bot, 2, MINUTE)])).allowed for _ in range(3)] == [True, True, False]


async def test_a_pass_reports_the_tightest_tier(redis_client) -> None:
    limiter = TieredLimiter(redis_client, FrozenClock())
    decision = await limiter.hit([Tier("bot", uid(), 50, MINUTE), Tier("session", uid(), 3, MINUTE)])
    assert decision.allowed and decision.tier == "session" and decision.limit == 3 and decision.remaining == 2
    assert decision.headers() == {"RateLimit-Limit": "3", "RateLimit-Remaining": "2", "RateLimit-Reset": "60"}


async def test_concurrent_requests_never_pass_a_full_tier(redis_client) -> None:
    limiter = TieredLimiter(redis_client, FrozenClock())
    tiers = [Tier("widget", uid(), 7, MINUTE), Tier("ip", uid(), 100, MINUTE)]
    decisions = await asyncio.gather(*(limiter.hit(tiers) for _ in range(40)))
    assert sum(d.allowed for d in decisions) == 7


def test_request_tiers_run_widest_first_and_skip_unknown_ids() -> None:
    tiers = request_tiers(scope(ip="1.2.3.4", bot_id="b", session_id="s", institution_id="i"), RATES)
    assert [t.name for t in tiers] == ["global", "institution", "bot", "session", "ip"]
    assert [t.limit for t in tiers] == [1000, 100, 50, 3, 5]
    every = request_tiers(scope(ip="1.2.3.4", institution_id="i", bot_id="b", widget_id="w", api_key_id="k", session_id="s"), RATES)
    assert [t.name for t in every] == ["global", "institution", "bot", "widget", "api_key", "session", "ip"]


async def test_check_rate_answers_429_with_retry_after_and_ratelimit_headers(redis_client) -> None:
    limiter = TieredLimiter(redis_client, FrozenClock())
    who = scope(session_id=uid(), bot_id=uid())
    for _ in range(3):
        await check_rate(limiter, who, RATES)
    with pytest.raises(ProblemError) as refused:
        await check_rate(limiter, who, RATES)
    assert refused.value.status == 429 and refused.value.code == "rate_limited"
    assert refused.value.headers == {
        "RateLimit-Limit": "3", "RateLimit-Remaining": "0", "RateLimit-Reset": "60", "Retry-After": "60",
    }


@pytest.mark.parametrize("tiers", [
    [],
    [Tier("ip", "a", 0, MINUTE)],
    [Tier("ip", "a", 1, timedelta(0))],
    [Tier("ip", "a", 1, MINUTE), Tier("ip", "b", 1, MINUTE)],
])
async def test_invalid_tiers_are_refused_before_redis(redis_client, tiers) -> None:
    with pytest.raises(ValueError):
        await TieredLimiter(redis_client, FrozenClock()).hit(tiers)


async def test_redis_down_fails_closed_with_503(redis_client) -> None:
    class DownScript:
        async def __call__(self, **kwargs):
            raise RedisConnectionError("down")

    limiter = TieredLimiter(redis_client, FrozenClock())
    limiter._script = DownScript()
    with pytest.raises(LimiterUnavailable) as down:
        await check_rate(limiter, scope(), RATES)
    assert down.value.status == 503 and down.value.headers == {"Retry-After": "5"}
    with pytest.raises(LimiterUnavailable):
        await spend_question(limiter, FrozenClock(), subject="s", ip="i", widget_id="w", bot_id="b", allowance=(3, HOUR), zone="Europe/Istanbul")


# --- question allowance --------------------------------------------------------------------------


async def test_the_allowance_counts_down_and_renews_when_the_oldest_question_leaves(redis_client) -> None:
    clock = FrozenClock(datetime(2026, 12, 14, 9, 0, tzinfo=UTC))
    limiter = TieredLimiter(redis_client, clock)
    who = {"subject": uid(), "ip": uid(), "widget_id": uid(), "bot_id": uid(), "allowance": (3, timedelta(hours=6)), "zone": "Europe/Istanbul"}
    left = []
    for _ in range(3):
        left.append((await spend_question(limiter, clock, **who)).remaining)
        clock.advance(timedelta(minutes=30))
    assert left == [2, 1, 0]
    with pytest.raises(AllowanceExhausted) as spent:
        await spend_question(limiter, clock, **who)
    error = spent.value
    # The first question (09:00 UTC) leaves the window at 15:00 UTC = 18:00 in Istanbul.
    assert error.status == 429 and error.code == "usage_limit_reached"
    assert error.resets_at == datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    assert error.extensions == {"resets_at": "2026-12-14T15:00:00+00:00", "resets_local": "18:00"}
    assert error.headers == {"Retry-After": str(int(timedelta(hours=4, minutes=30).total_seconds()))}
    clock.advance(timedelta(hours=4, minutes=30))
    assert (await spend_question(limiter, clock, **who)).remaining == 0


async def test_a_cleared_id_meets_the_ip_ceiling_at_twenty_times_the_allowance(redis_client) -> None:
    clock = FrozenClock()
    limiter = TieredLimiter(redis_client, clock)
    ip, bot = uid(), uid()
    spent = 0
    with pytest.raises(AllowanceExhausted):
        while True:
            # A new random id for every question, over the bot's widgets: the IP tier counts them all.
            widget = f"w{spent % 3}"
            await spend_question(limiter, clock, subject=uid(), ip=ip, widget_id=widget, bot_id=bot, allowance=(2, HOUR), zone="UTC")
            spent += 1
    assert spent == 40 == 2 * IP_ALLOWANCE_FACTOR  # 20 times the allowance (SEC-061)
    # Another bot's allowance on the same IP is its own.
    assert (await spend_question(limiter, clock, subject=uid(), ip=ip, widget_id="w0", bot_id=uid(), allowance=(2, HOUR), zone="UTC")).remaining == 1


def test_the_subject_key_is_an_hmac_scoped_to_the_widget() -> None:
    secret = b"k" * 32
    key = subject_key(secret, "w1", "raw-id")
    assert "raw-id" not in key and len(key) == 64
    assert key == subject_key(secret, "w1", "raw-id")
    assert key != subject_key(secret, "w2", "raw-id") and key != subject_key(b"x" * 32, "w1", "raw-id")


@pytest.mark.parametrize(("bot", "expected"), [
    ({}, (10, timedelta(hours=6))),
    ({"question_allowance": 20, "question_window_hours": 12}, (20, timedelta(hours=12))),
    ({"question_allowance": 500, "question_window_hours": 100}, (50, timedelta(hours=24))),  # platform caps
    ({"question_allowance": 0, "question_window_hours": -3}, (10, timedelta(hours=6))),
    ({"question_allowance": "20", "question_window_hours": True}, (10, timedelta(hours=6))),
])
def test_a_bot_sets_its_own_allowance_within_the_platform_caps(bot, expected) -> None:
    settings = AllowanceSettings(questions=10, window=timedelta(hours=6), max_questions=50, max_window=timedelta(hours=24))
    assert settings.for_bot(bot) == expected


def test_settings_carry_the_tiers_and_the_allowance(settings) -> None:
    rates = RateSettings.from_settings(settings)
    assert rates.session_per_minute == settings.rate_session_per_minute
    allowance = AllowanceSettings.from_settings(settings)
    assert allowance.questions == settings.question_allowance
    assert allowance.for_bot({})[0] <= allowance.max_questions


# --- the problem body ----------------------------------------------------------------------------


@pytest.mark.parametrize(("lang", "detail"), [
    ("tr", "Soru hakkınız doldu; 18:00 itibarıyla yenilenir."),
    ("en", "You have used all your questions; they renew at 18:00."),
])
async def test_the_problem_body_says_when_the_allowance_renews(lang: str, detail: str) -> None:
    import httpx
    from fastapi import FastAPI

    from app.errors import install_error_handlers

    app = FastAPI()
    install_error_handlers(app)

    @app.get("/ask")
    async def ask():
        now = datetime(2026, 12, 14, 14, 58, 30, tzinfo=UTC)
        raise AllowanceExhausted(datetime(2026, 12, 14, 15, 0, tzinfo=UTC), "Europe/Istanbul", 90_000, now)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        response = await client.get("/ask", headers={"Accept-Language": lang})
    body = response.json()
    assert response.status_code == 429 and response.headers["Retry-After"] == "90"
    assert body["code"] == "usage_limit_reached" and body["detail"] == detail
    assert body["resets_at"] == "2026-12-14T15:00:00+00:00" and body["resets_local"] == "18:00"


async def test_an_extension_never_overrides_a_standard_member() -> None:
    import httpx
    from fastapi import FastAPI

    from app.errors import install_error_handlers

    app = FastAPI()
    install_error_handlers(app)

    @app.get("/x")
    async def x():
        raise ProblemError(409, "conflict", extensions={"status": "200", "code": "ok", "note": "n"})

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        body = (await client.get("/x")).json()
    assert body["status"] == 409 and body["code"] == "conflict" and body["note"] == "n" and "detail" not in body


# --- review round 1 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("now", "shown"), [
    (datetime(2026, 12, 14, 10, 0, tzinfo=UTC), "18:00"),
    (datetime(2026, 12, 13, 21, 30, tzinfo=UTC), "18:00"),  # 00:30 local: already the same local day
    (datetime(2026, 12, 13, 20, 0, tzinfo=UTC), "14.12.2026 18:00"),  # 23:00 local the day before
    (datetime(2026, 12, 8, 15, 0, tzinfo=UTC), "14.12.2026 18:00"),
])
def test_a_renewal_on_another_day_carries_its_date(now: datetime, shown: str) -> None:
    error = AllowanceExhausted(datetime(2026, 12, 14, 15, 0, tzinfo=UTC), "Europe/Istanbul", 1000, now)
    assert error.extensions["resets_local"] == shown


@pytest.mark.parametrize("zone", ["", "Europe/Istanbull", "../etc/passwd", "A" * 300, "Europe", "Europe/"])
def test_an_unknown_zone_falls_back_to_utc(zone: str) -> None:
    error = AllowanceExhausted(datetime(2026, 12, 14, 15, 0, tzinfo=UTC), zone, 1000, datetime(2026, 12, 14, 9, 0, tzinfo=UTC))
    assert error.status == 429 and error.extensions["resets_local"] == "15:00"


async def test_requests_with_no_address_share_one_ip_bucket(redis_client) -> None:
    limiter = TieredLimiter(redis_client, FrozenClock())
    rates = RateSettings(1000, 1000, 1000, 1000, 1000, 1000, 2)
    tiers = request_tiers(RequestScope(ip=""), rates)
    assert [t.name for t in tiers] == ["global", "ip"]
    # Shared with every other address-less request (other tests' too): never a third pass.
    passed = [(await limiter.hit(request_tiers(RequestScope(ip=""), rates))).allowed for _ in range(3)]
    assert passed[-1] is False


async def test_a_lowered_limit_renews_when_enough_entries_have_left(redis_client) -> None:
    clock = FrozenClock()
    limiter = TieredLimiter(redis_client, clock)
    key = uid()
    for _ in range(5):
        assert (await limiter.hit([Tier("subject", key, 5, HOUR)])).allowed
        clock.advance(timedelta(minutes=1))
    # Now 5 entries at 0..4 min; the limit drops to 2: a slot frees when the entry at 3 min leaves.
    refused = await limiter.hit([Tier("subject", key, 2, HOUR)])
    assert not refused.allowed and refused.reset_ms == (60 + 3 - 5) * 60_000
    clock.advance(timedelta(milliseconds=refused.reset_ms))
    assert (await limiter.hit([Tier("subject", key, 2, HOUR)])).allowed


async def test_tier_ids_never_name_a_redis_key(redis_client) -> None:
    limiter = TieredLimiter(redis_client, FrozenClock())
    token = "session-token-" + uid()
    await limiter.hit([Tier("session", token, 3, MINUTE)])
    names = [k async for k in redis_client.scan_iter(match="rl:t:session:*", count=1000)]
    assert names and not any(token in (n.decode() if isinstance(n, bytes) else n) for n in names)


# --- review round 3 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("ip", "key"), [
    ("192.0.2.7", "192.0.2.7"),
    (" 192.0.2.7 ", "192.0.2.7"),
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
    ("2001:0db8:0001:0002:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),
    ("::ffff:192.0.2.7", "192.0.2.7"),
    ("", "unknown"),
    ("not-an-ip", "unknown"),
    ("192.0.2.7:443", "192.0.2.7"),
    ("[2001:db8:1:2::1]", "2001:db8:1:2::/64"),
    ("[2001:db8:1:2::1]:8443", "2001:db8:1:2::/64"),
    ("[::ffff:192.0.2.7]:80", "192.0.2.7"),
    ("192.0.2.7:", "unknown"),
    ("192.0.2.7:123456", "unknown"),
    ("[not-an-ip]:80", "unknown"),
    ("2001:db8::1:443", "2001:db8::/64"),  # bare IPv6: the last group is part of the address
])
def test_an_address_is_counted_by_its_canonical_form_or_ipv6_prefix(ip: str, key: str) -> None:
    from app.services.limits.tiers import address_key

    assert address_key(ip) == key


async def test_changing_the_interface_id_inside_a_64_meets_the_same_ceiling(redis_client) -> None:
    clock = FrozenClock()
    limiter = TieredLimiter(redis_client, clock)
    bot = uid()
    prefix = f"2001:db8:{secrets.randbelow(65535):x}:{secrets.randbelow(65535):x}"
    spent = 0
    with pytest.raises(AllowanceExhausted):
        while True:
            ip = f"{prefix}:{secrets.randbelow(65535):x}::{spent + 1:x}"
            await spend_question(limiter, clock, subject=uid(), ip=ip, widget_id="w", bot_id=bot, allowance=(1, HOUR), zone="UTC")
            spent += 1
    assert spent == 20


def test_the_request_ip_tier_counts_an_ipv6_client_by_its_prefix() -> None:
    a = request_tiers(RequestScope(ip="2001:db8:1:2::1"), RATES)[-1]
    b = request_tiers(RequestScope(ip="2001:db8:1:2:ffff::9"), RATES)[-1]
    assert a.name == b.name == "ip" and a.key == b.key == "2001:db8:1:2::/64"


def test_the_ip_tier_leaves_room_for_a_campus_nat(settings) -> None:
    # Many students share one campus address: the IP tier holds many sessions' worth.
    assert settings.rate_ip_per_minute >= 20 * settings.rate_session_per_minute


# --- review round 5 ---------------------------------------------------------------------------------


async def test_the_ip_ceiling_follows_the_configured_factor(redis_client) -> None:
    clock = FrozenClock()
    limiter = TieredLimiter(redis_client, clock)
    ip, bot = uid(), uid()
    spent = 0
    with pytest.raises(AllowanceExhausted):
        while True:
            await spend_question(limiter, clock, subject=uid(), ip=ip, widget_id="w", bot_id=bot, allowance=(2, HOUR), zone="UTC", ip_factor=50)
            spent += 1
    assert spent == 100


def test_the_global_tier_outweighs_many_full_ips(settings) -> None:
    # A few clients filling their own IP tiers never fill the platform's.
    assert settings.rate_global_per_minute >= 100 * settings.rate_ip_per_minute
    assert settings.rate_global_per_minute >= 10 * settings.rate_institution_per_minute
    assert AllowanceSettings.from_settings(settings).ip_factor == settings.question_ip_factor == IP_ALLOWANCE_FACTOR


def test_compose_passes_every_limit_setting_to_the_app() -> None:
    from pathlib import Path

    compose = (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text(encoding="utf-8")
    for name in ["RATE_GLOBAL_PER_MINUTE", "RATE_INSTITUTION_PER_MINUTE", "RATE_BOT_PER_MINUTE", "RATE_WIDGET_PER_MINUTE",
                 "RATE_API_KEY_PER_MINUTE", "RATE_SESSION_PER_MINUTE", "RATE_IP_PER_MINUTE", "QUESTION_ALLOWANCE",
                 "QUESTION_WINDOW_HOURS", "QUESTION_ALLOWANCE_MAX", "QUESTION_WINDOW_HOURS_MAX", "QUESTION_IP_FACTOR"]:
        assert f"  {name}: ${{{name}:-" in compose, name


# --- review round 6 ---------------------------------------------------------------------------------


async def test_a_refusal_waits_for_the_latest_full_tier(redis_client) -> None:
    clock = FrozenClock()
    limiter = TieredLimiter(redis_client, clock)
    subject, ip = uid(), uid()
    assert (await limiter.hit([Tier("subject_ip", ip, 1, HOUR)])).allowed  # full until 60 min
    clock.advance(timedelta(minutes=50))
    assert (await limiter.hit([Tier("subject", subject, 1, timedelta(minutes=20))])).allowed  # full until 70 min
    clock.advance(timedelta(minutes=5))
    refused = await limiter.hit([Tier("subject_ip", ip, 1, HOUR), Tier("subject", subject, 1, timedelta(minutes=20))])
    assert not refused.allowed and refused.tier == "subject_ip"  # the widest full tier is named
    assert refused.reset_ms == 15 * 60_000  # but the wait is the later one: the subject's at 70 min
    clock.advance(timedelta(milliseconds=refused.reset_ms))
    assert (await limiter.hit([Tier("subject_ip", ip, 1, HOUR), Tier("subject", subject, 1, timedelta(minutes=20))])).allowed


def test_each_shared_tier_leaves_room_beyond_one_client(settings) -> None:
    # One client (or one campus address) filling its own tier never fills a shared one.
    assert settings.rate_widget_per_minute >= 10 * settings.rate_ip_per_minute
    assert settings.rate_bot_per_minute >= settings.rate_widget_per_minute
    assert settings.rate_institution_per_minute >= 10 * settings.rate_bot_per_minute
    assert settings.rate_global_per_minute >= 10 * settings.rate_institution_per_minute
    assert settings.rate_ip_per_minute >= 20 * settings.rate_session_per_minute
