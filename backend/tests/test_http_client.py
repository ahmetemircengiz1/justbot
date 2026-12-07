# covers: SEC-080

from __future__ import annotations

import httpx
import pytest

from app.services.http import OutboundBlocked, ResponseTooLarge, build_client, read_capped

ALLOWED = ["generativelanguage.googleapis.com"]


def mock(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


async def test_allowlisted_https_host_passes() -> None:
    client = build_client(ALLOWED, 5, 1000, transport=mock(lambda r: httpx.Response(200, text="ok")))
    async with client:
        r = await client.get("https://generativelanguage.googleapis.com/v1/x")
    assert r.status_code == 200


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.com/",
        "http://generativelanguage.googleapis.com/",
        "https://169.254.169.254/latest/meta-data",
        "https://generativelanguage.googleapis.com.evil.com/",
    ],
)
async def test_other_targets_are_blocked(url: str) -> None:
    client = build_client(ALLOWED, 5, 1000, transport=mock(lambda r: httpx.Response(200)))
    async with client:
        with pytest.raises(OutboundBlocked):
            await client.get(url)


async def test_redirects_are_not_followed() -> None:
    client = build_client(
        ALLOWED, 5, 1000, transport=mock(lambda r: httpx.Response(302, headers={"location": "https://evil.example.com/"}))
    )
    async with client:
        r = await client.get("https://generativelanguage.googleapis.com/")
    assert r.status_code == 302


async def test_declared_oversize_response_rejected() -> None:
    client = build_client(ALLOWED, 5, 10, transport=mock(lambda r: httpx.Response(200, content=b"x" * 100)))
    async with client:
        with pytest.raises(ResponseTooLarge):
            await client.get("https://generativelanguage.googleapis.com/")


async def test_streamed_body_is_capped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=httpx.ByteStream(b"y" * 100))

    client = build_client(ALLOWED, 5, 10_000, transport=mock(handler))
    async with client:
        async with client.stream("GET", "https://generativelanguage.googleapis.com/") as r:
            with pytest.raises(ResponseTooLarge):
                await read_capped(r, 50)


async def test_undeclared_length_body_is_capped_for_buffered_calls() -> None:
    async def chunks():
        for _ in range(100):
            yield b"z" * 100

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, stream=_Gen(chunks()))

    client = build_client(ALLOWED, 5, 1_000, transport=mock(handler))
    async with client:
        with pytest.raises(ResponseTooLarge):
            await client.get("https://generativelanguage.googleapis.com/")


class _Gen(httpx.AsyncByteStream):
    def __init__(self, gen) -> None:
        self._gen = gen

    async def __aiter__(self):
        async for c in self._gen:
            yield c
