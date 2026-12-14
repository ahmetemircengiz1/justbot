# covers: SEC-064, SEC-080, SEC-065, API-003
"""Turnstile adapter over a mock transport and the single-use human gate over real Redis."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from app.providers.base import ProviderError, ProviderErrorKind
from app.providers.fakes import FakeHumanCheck
from app.providers.human_check import HumanCheckResult
from app.providers.turnstile import MAX_RESPONSE_BYTES, VERIFY_URL, TurnstileHumanCheck
from app.services.http import build_client
from app.services.limits import LimiterUnavailable
from app.services.limits.human import HumanCheckFailed, HumanGate, human_check_mode

HOST = "challenges.cloudflare.com"
SECRET = "0x4AAAAAAA-test-secret"


def _adapter(handler) -> tuple[TurnstileHumanCheck, httpx.AsyncClient]:
    client = build_client([HOST], 5, 1024 * 1024, transport=httpx.MockTransport(handler))
    return TurnstileHumanCheck(SECRET, lambda: client), client


def _reply(payload, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=payload)

    return handler


# --- adapter ---------------------------------------------------------------------------------------


async def test_a_good_token_is_verified_with_the_secret_in_the_body_only() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"success": True, "action": "widget_session", "hostname": "www.ytu.edu.tr"})

    adapter, client = _adapter(handler)
    async with client:
        result = await adapter.verify("tok-1", action="widget_session", remote_ip="192.0.2.7")
    assert result == HumanCheckResult(ok=True, hostname="www.ytu.edu.tr")
    (request,) = seen
    assert str(request.url) == VERIFY_URL and request.method == "POST"
    assert json.loads(request.content) == {"secret": SECRET, "response": "tok-1", "remoteip": "192.0.2.7"}
    assert SECRET not in str(request.url) and not any(SECRET in v for v in request.headers.values())


@pytest.mark.parametrize(("codes", "reason"), [
    (["timeout-or-duplicate"], "expired_or_reused"),
    (["invalid-input-response"], "invalid_token"),
    (["missing-input-response"], "missing_token"),
])
async def test_a_bad_token_is_an_answer(codes, reason) -> None:
    adapter, client = _adapter(_reply({"success": False, "error-codes": codes}))
    async with client:
        assert await adapter.verify("t", action="a") == HumanCheckResult(ok=False, reason=reason)


async def test_a_token_for_another_action_is_refused() -> None:
    adapter, client = _adapter(_reply({"success": True, "action": "login", "hostname": "h"}))
    async with client:
        assert (await adapter.verify("t", action="widget_session")).reason == "action_mismatch"


@pytest.mark.parametrize(("handler", "kind"), [
    (_reply({"success": False, "error-codes": ["invalid-input-secret"]}), ProviderErrorKind.AUTH),
    (_reply({"success": False, "error-codes": ["bad-request"]}), ProviderErrorKind.AUTH),
    (_reply({"success": False, "error-codes": ["timeout-or-duplicate", "bad-request"]}), ProviderErrorKind.AUTH),
    (_reply({"success": False, "error-codes": ["internal-error"]}), ProviderErrorKind.UNAVAILABLE),
    (_reply({"success": False, "error-codes": []}), ProviderErrorKind.UNAVAILABLE),
    (_reply({"success": "yes"}), ProviderErrorKind.UNAVAILABLE),
    (_reply(["not", "an", "object"]), ProviderErrorKind.UNAVAILABLE),
    (_reply({"success": False, "error-codes": "x"}), ProviderErrorKind.UNAVAILABLE),
    (_reply({}, status=500), ProviderErrorKind.UNAVAILABLE),
    (lambda r: httpx.Response(200, content=b"{" * 10), ProviderErrorKind.UNAVAILABLE),
    (lambda r: httpx.Response(200, content=b" " * (MAX_RESPONSE_BYTES + 1)), ProviderErrorKind.UNAVAILABLE),
])
async def test_a_confused_or_failing_verifier_is_a_provider_error(handler, kind) -> None:
    adapter, client = _adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await adapter.verify("t", action="a")
    assert caught.value.kind == kind and SECRET not in str(caught.value) and SECRET not in caught.value.detail


async def test_a_timeout_is_a_provider_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    adapter, client = _adapter(handler)
    async with client:
        with pytest.raises(ProviderError) as caught:
            await adapter.verify("t", action="a")
    assert caught.value.kind == ProviderErrorKind.TIMEOUT


async def test_a_host_outside_the_allowlist_is_blocked() -> None:
    client = build_client(["other.example.com"], 5, 1000, transport=httpx.MockTransport(_reply({"success": True})))
    async with client:
        with pytest.raises(ProviderError) as caught:
            await TurnstileHumanCheck(SECRET, lambda: client).verify("t", action="a")
    assert caught.value.kind == ProviderErrorKind.UNAVAILABLE


@pytest.mark.parametrize("token", ["", "x" * 2049, "tökén"])
async def test_an_impossible_token_never_leaves_the_server(token) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no call expected")

    adapter, client = _adapter(handler)
    async with client:
        assert (await adapter.verify(token, action="a")).ok is False


def test_the_secret_never_shows_in_repr() -> None:
    adapter = TurnstileHumanCheck(SECRET, lambda: None)  # type: ignore[arg-type,return-value]
    assert SECRET not in repr(adapter)
    with pytest.raises(ValueError):
        TurnstileHumanCheck("", lambda: None)  # type: ignore[arg-type,return-value]


# --- the gate --------------------------------------------------------------------------------------

# The hosted chat page (SEC-092): where a real token is solved.
ORIGINS = ["https://www.ytu.edu.tr", "http://localhost:5173"]


def token() -> str:
    return "fake-" + uuid.uuid4().hex


def gate(redis, hostname: str = "www.ytu.edu.tr") -> tuple[HumanGate, FakeHumanCheck]:
    check = FakeHumanCheck(valid_tokens=frozenset(), hostname=hostname)
    return HumanGate(check, redis), check


@pytest.mark.redis
async def test_a_token_opens_once(redis_client) -> None:
    human, check = gate(redis_client)
    t = token()
    check.valid_tokens = frozenset({t})
    await human.require(t, action="widget_session", remote_ip=None, chat_origins=ORIGINS)
    with pytest.raises(HumanCheckFailed):  # the verifier would still say yes: the gate does not ask
        await human.require(t, action="widget_session", remote_ip=None, chat_origins=ORIGINS)
    assert check.calls == ["widget_session"]


@pytest.mark.redis
async def test_concurrent_replays_open_only_once(redis_client) -> None:
    import asyncio

    human, check = gate(redis_client)
    t = token()
    check.valid_tokens = frozenset({t})

    async def one() -> bool:
        try:
            await human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS)
            return True
        except HumanCheckFailed:
            return False

    assert sum(await asyncio.gather(*(one() for _ in range(20)))) == 1


@pytest.mark.redis
@pytest.mark.parametrize("hostname", ["evil.example", "", "ytu.edu.tr", "www.ytu.edu.tr.evil.example", "evil.www.ytu.edu.tr", "evilwww.ytu.edu.tr"])
async def test_a_token_solved_on_another_page_is_refused(redis_client, hostname) -> None:
    human, check = gate(redis_client, hostname)
    t = token()
    check.valid_tokens = frozenset({t})
    with pytest.raises(HumanCheckFailed):
        await human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS)


@pytest.mark.redis
async def test_a_port_in_the_origin_does_not_hide_its_host(redis_client) -> None:
    human, check = gate(redis_client, "localhost")
    t = token()
    check.valid_tokens = frozenset({t})
    await human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS)


@pytest.mark.redis
async def test_no_chat_origin_opens_nothing(redis_client) -> None:
    human, check = gate(redis_client)
    t = token()
    check.valid_tokens = frozenset({t})
    with pytest.raises(HumanCheckFailed):
        await human.require(t, action="a", remote_ip=None, chat_origins=[])


@pytest.mark.redis
async def test_a_bad_token_is_refused_with_403(redis_client) -> None:
    human, _ = gate(redis_client)
    with pytest.raises(HumanCheckFailed) as refused:
        await human.require(token(), action="a", remote_ip=None, chat_origins=ORIGINS)
    assert (refused.value.status, refused.value.code) == (403, "human_check_failed")


@pytest.mark.redis
@pytest.mark.parametrize("bad", ["", "x" * 2049, "tökén", None, 12])
async def test_an_impossible_token_is_refused_without_a_call(redis_client, bad) -> None:
    human, check = gate(redis_client)
    with pytest.raises(HumanCheckFailed):
        await human.require(bad, action="a", remote_ip=None, chat_origins=ORIGINS)  # type: ignore[arg-type]
    assert check.calls == []


@pytest.mark.redis
async def test_an_unreachable_verifier_refuses(redis_client) -> None:
    human, check = gate(redis_client)
    t = token()
    check.valid_tokens = frozenset({t})
    check.injection.fail_with = ProviderError(ProviderErrorKind.TIMEOUT, "fake-human-check")
    with pytest.raises(HumanCheckFailed):
        await human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS)


@pytest.fixture
async def dead_redis(redis_settings):
    from app.redis_client import create_redis

    client = create_redis(redis_settings.model_copy(update={"redis_port": 1}))
    yield client
    await client.aclose()


async def test_redis_down_refuses_with_503(dead_redis) -> None:
    human, check = gate(dead_redis)
    t = token()
    check.valid_tokens = frozenset({t})
    with pytest.raises(LimiterUnavailable):
        await human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS)
    assert check.calls == []


@pytest.mark.parametrize(("settings", "mode"), [
    (None, "invisible"), ({}, "invisible"), ({"human_check_mode": "always"}, "always"),
    ({"human_check_mode": "ALWAYS"}, "invisible"), ({"human_check_mode": True}, "invisible"),
])
def test_only_an_explicit_always_asks_every_time(settings, mode) -> None:
    assert human_check_mode(settings) == mode


def test_the_human_check_is_built_from_the_secret(settings) -> None:
    from app.providers import build_human_check, fake_providers

    assert isinstance(build_human_check(settings, fake_providers()), FakeHumanCheck)
    real = settings.model_copy(update={"provider_mode": "real"})
    assert build_human_check(real, None) is None  # no secret: no widget session opens
    with_secret = settings.model_copy(update={"turnstile_secret_key": __import__("pydantic").SecretStr(SECRET)})
    assert isinstance(build_human_check(with_secret, fake_providers()), TurnstileHumanCheck)
    assert HOST not in settings.outbound_allowed_hosts  # no secret: no Turnstile egress
    assert HOST in Settings_with_secret(settings).outbound_allowed_hosts


# --- review round 1 ---------------------------------------------------------------------------------


async def test_an_oversized_declared_reply_is_a_provider_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": str(50 * 1024 * 1024)}, content=b"{}")

    client = build_client([HOST], 5, 1024, transport=httpx.MockTransport(handler))
    async with client:
        with pytest.raises(ProviderError):
            await TurnstileHumanCheck(SECRET, lambda: client).verify("t", action="a")


async def test_no_outbound_client_is_a_provider_error() -> None:
    def missing():
        raise RuntimeError("outbound client not started")

    with pytest.raises(ProviderError):
        await TurnstileHumanCheck(SECRET, missing).verify("t", action="a")


@pytest.mark.parametrize(("origin", "host"), [
    ("https://www.ytu.edu.tr", "www.ytu.edu.tr"),
    ("https://WWW.YTU.EDU.TR.", "www.ytu.edu.tr"),
    ("https://user@www.ytu.edu.tr:8443/path", "www.ytu.edu.tr"),
    ("http://[::1]:5173", "::1"),
    ("www.ytu.edu.tr", "www.ytu.edu.tr"),
    ("https://*.ytu.edu.tr", "*.ytu.edu.tr"),
    ("", ""),
])
def test_hosts_are_compared_in_one_form(origin, host) -> None:
    from app.services.limits.human import _host_of

    assert _host_of(origin) == host


@pytest.mark.redis
@pytest.mark.parametrize(("reported", "origins"), [
    ("www.ytu.edu.tr.", ["https://www.ytu.edu.tr"]),
    ("WWW.ytu.edu.tr", ["https://user@www.ytu.edu.tr:443/"]),
    ("::1", ["http://[::1]:5173"]),
])
async def test_a_real_host_in_another_spelling_is_accepted(redis_client, reported, origins) -> None:
    human, check = gate(redis_client, reported)
    t = token()
    check.valid_tokens = frozenset({t})
    await human.require(t, action="a", remote_ip=None, chat_origins=origins)


@pytest.mark.redis
async def test_a_wildcard_origin_matches_nothing(redis_client) -> None:
    human, check = gate(redis_client, "bolum.ytu.edu.tr")
    t = token()
    check.valid_tokens = frozenset({t})
    with pytest.raises(HumanCheckFailed):
        await human.require(t, action="a", remote_ip=None, chat_origins=["https://*.ytu.edu.tr"])


@pytest.mark.redis
@pytest.mark.parametrize("failure", [ProviderError(ProviderErrorKind.UNAVAILABLE, "fake-human-check"), RuntimeError("bug")])
async def test_a_verifier_that_cannot_judge_releases_the_token(redis_client, failure) -> None:
    human, check = gate(redis_client)
    t = token()
    check.valid_tokens = frozenset({t})
    check.injection.fail_with = failure  # type: ignore[assignment]
    with pytest.raises(HumanCheckFailed):
        await human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS)
    check.injection.fail_with = None
    await human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS)  # the same token, retried


@pytest.mark.redis
async def test_a_refused_token_stays_used(redis_client) -> None:
    human, check = gate(redis_client)
    t = token()
    with pytest.raises(HumanCheckFailed):  # the verifier said no
        await human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS)
    check.valid_tokens = frozenset({t})
    with pytest.raises(HumanCheckFailed):
        await human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS)
    assert len(check.calls) == 1


def test_a_turnstile_secret_always_allows_its_host(strong_secrets) -> None:
    from app.config import Environment, Settings

    old = Settings(justbot_env=Environment.TEST, outbound_allowed_hosts=["generativelanguage.googleapis.com"],
                   turnstile_secret_key=SECRET, **strong_secrets)
    assert HOST in old.outbound_allowed_hosts and "generativelanguage.googleapis.com" in old.outbound_allowed_hosts
    without = Settings(justbot_env=Environment.TEST, outbound_allowed_hosts=["generativelanguage.googleapis.com"], **strong_secrets)
    assert HOST not in without.outbound_allowed_hosts


def test_only_the_api_gets_the_turnstile_secret() -> None:
    from pathlib import Path

    import yaml

    compose = yaml.safe_load((Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "TURNSTILE_SECRET_KEY" in compose["services"]["api"]["environment"]
    assert "TURNSTILE_SECRET_KEY" not in compose["services"]["worker"]["environment"]


@pytest.mark.redis
async def test_an_unparsable_origin_never_matches_an_empty_host(redis_client) -> None:
    human, check = gate(redis_client, "")
    t = token()
    check.valid_tokens = frozenset({t})
    with pytest.raises(HumanCheckFailed):
        await human.require(t, action="a", remote_ip=None, chat_origins=["https://", "::::"])


def Settings_with_secret(settings):
    from app.config import Settings

    return Settings(**{**settings.model_dump(), "turnstile_secret_key": SECRET})


# --- review round 3 ---------------------------------------------------------------------------------


@pytest.mark.redis
async def test_a_cancelled_verification_releases_the_token(redis_client) -> None:
    import asyncio

    human, check = gate(redis_client)
    t = token()
    check.valid_tokens = frozenset({t})
    check.injection.delay_s = 5
    attempt = asyncio.ensure_future(human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS))
    await asyncio.sleep(0.05)
    attempt.cancel()
    with pytest.raises(asyncio.CancelledError):
        await attempt
    check.injection.delay_s = 0
    await human.require(t, action="a", remote_ip=None, chat_origins=ORIGINS)  # the same token, retried


@pytest.mark.parametrize(("env", "secret", "problem"), [
    ("test", "", None),
    ("local", "", None),
    ("prod", "", "missing"),
    ("prod", "change-me", "placeholder or test secret"),
    ("prod", "1x0000000000000000000000000000000AA", "placeholder or test secret"),
    ("prod", "3x0000000000000000000000000000000AA", "placeholder or test secret"),
    ("prod", "0x4AAAAAAABkMYinukE8nzYS_realistic", None),
])
def test_outside_local_the_api_needs_a_real_turnstile_secret(settings, env, secret, problem) -> None:
    from app.config import Environment, turnstile_secret_problem
    from app.providers import build_human_check

    changed = settings.model_copy(update={"justbot_env": Environment(env), "turnstile_secret_key": __import__("pydantic").SecretStr(secret)})
    assert turnstile_secret_problem(changed) == problem
    if problem is not None:
        assert build_human_check(changed, None) is None


# --- review round 4 ---------------------------------------------------------------------------------


@pytest.mark.redis
async def test_a_token_is_checked_against_the_chat_origin_not_the_embedding_site(redis_client, settings) -> None:
    from app.services.limits.human import _host_of

    chat = _host_of(settings.public_chat_origin)
    human, check = gate(redis_client, chat)
    t = token()
    check.valid_tokens = frozenset({t})
    await human.require(t, action="a", remote_ip=None, chat_origins=[settings.public_chat_origin])
    embedding_site, check2 = gate(redis_client, "www.ytu.edu.tr")
    t2 = token()
    check2.valid_tokens = frozenset({t2})
    with pytest.raises(HumanCheckFailed):  # solved outside the hosted chat page
        await embedding_site.require(t2, action="a", remote_ip=None, chat_origins=[settings.public_chat_origin])


# --- review round 5 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["  0x4AAAAAAABkMYinukE8nzYS_realistic\n", "\t0x4AAAAAAABkMYinukE8nzYS_realistic "])
def test_the_turnstile_secret_is_stripped_once_for_everyone(strong_secrets, raw) -> None:
    from app.config import Environment, Settings, turnstile_secret_problem
    from app.providers import build_human_check

    prod_like = Settings(justbot_env=Environment.TEST, turnstile_secret_key=raw, **strong_secrets)
    assert prod_like.turnstile_secret_key.get_secret_value() == raw.strip()
    adapter = build_human_check(prod_like, None)
    assert isinstance(adapter, TurnstileHumanCheck) and adapter._secret == raw.strip()
    assert turnstile_secret_problem(prod_like) is None


def test_a_blank_secret_is_no_secret(strong_secrets) -> None:
    from app.config import Environment, Settings

    blank = Settings(justbot_env=Environment.TEST, turnstile_secret_key="   \n",
                     outbound_allowed_hosts=["generativelanguage.googleapis.com"], **strong_secrets)
    assert blank.turnstile_secret_key.get_secret_value() == "" and HOST not in blank.outbound_allowed_hosts
