"""The single outbound HTTP client (SEC-080).

All outbound calls (LLM, embedding, mail, captcha verification) go through
`shared_client()`. It never follows redirects, only talks to allowlisted hosts
over https, has timeouts and caps response size at the transport level, so the
cap holds for every call style (buffered `.get/.post` and streaming), with or
without Content-Length. Responses are requested uncompressed so the cap counts
the bytes that end up in memory. The crawler uses its own, separately audited
client (SEC-081, `build_crawl_client` below) and must not use this one.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from http.cookiejar import Cookie, CookieJar

import httpx

logger = logging.getLogger(__name__)


class OutboundBlocked(RuntimeError):
    """The request target is not allowed by the outbound policy."""


class ResponseTooLarge(RuntimeError):
    """The response body exceeded the configured cap."""


_client: httpx.AsyncClient | None = None


def host_allowed(url: httpx.URL, allowed_hosts: list[str]) -> bool:
    if url.scheme != "https":
        return False
    host = (url.host or "").lower().rstrip(".")
    return host in allowed_hosts


class _CappedStream(httpx.AsyncByteStream):
    def __init__(self, inner: httpx.AsyncByteStream, limit: int) -> None:
        self._inner = inner
        self._limit = limit

    async def __aiter__(self) -> AsyncIterator[bytes]:
        total = 0
        async for chunk in self._inner:
            total += len(chunk)
            if total > self._limit:
                await self._inner.aclose()
                raise ResponseTooLarge(f"response exceeds {self._limit} bytes")
            yield chunk

    async def aclose(self) -> None:
        await self._inner.aclose()


class CappedTransport(httpx.AsyncBaseTransport):
    """Wraps a transport; rejects declared-oversize responses and stops undeclared ones mid-stream."""

    def __init__(self, inner: httpx.AsyncBaseTransport, limit: int) -> None:
        self._inner = inner
        self._limit = limit

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._inner.handle_async_request(request)
        length = response.headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > self._limit:
            await response.aclose()
            raise ResponseTooLarge(f"response of {length} bytes exceeds {self._limit}")
        assert isinstance(response.stream, httpx.AsyncByteStream)
        return httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            stream=_CappedStream(response.stream, self._limit),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


def build_client(
    allowed_hosts: list[str],
    timeout_seconds: float,
    max_response_bytes: int,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """`transport` is for tests only (an in-memory MockTransport); it is still wrapped by the cap."""
    allowed = [h.lower().rstrip(".") for h in allowed_hosts]

    async def enforce_policy(request: httpx.Request) -> None:
        if not host_allowed(request.url, allowed):
            logger.warning("outbound_blocked host=%s scheme=%s", request.url.host, request.url.scheme)
            raise OutboundBlocked(f"outbound request to {request.url.host!r} is not allowed")

    inner = transport or httpx.AsyncHTTPTransport(
        limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
        trust_env=False,
    )
    return httpx.AsyncClient(
        follow_redirects=False,
        timeout=httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds)),
        event_hooks={"request": [enforce_policy]},
        headers={"accept-encoding": "identity"},
        trust_env=False,
        transport=CappedTransport(inner, max_response_bytes),
    )


def build_crawl_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """The crawler's client (SEC-081). It carries no policy of its own: `services/crawl/fetcher.py`
    is its only user and checks every URL and address before a request, pins the connection and
    caps the body. No redirects, proxies, cookies or kept connections. `transport` is for tests."""
    inner = transport or httpx.AsyncHTTPTransport(
        http2=False, limits=httpx.Limits(max_connections=20, max_keepalive_connections=0), trust_env=False
    )
    return httpx.AsyncClient(
        follow_redirects=False, timeout=httpx.Timeout(15.0), cookies=_NoCookies(), trust_env=False, transport=inner
    )


class _NoCookies(CookieJar):
    """Keeps and sends nothing."""

    def set_cookie(self, cookie: Cookie) -> None:
        return None


INTERNAL_KEEPALIVE_SECONDS = 2.0


def build_internal_client(
    base_url: str,
    timeout_seconds: float,
    max_response_bytes: int,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """A client for one internal service on the compose network (the reranker), not the internet.

    Plain http is allowed because the peer is on an internal network with no route out, but
    only to that one scheme, host and port: any other target is blocked like an outbound one.
    No redirects, no proxies from the environment, the same response cap.
    """
    origin = httpx.URL(base_url)

    async def only_that_service(request: httpx.Request) -> None:
        url = request.url
        if (url.scheme, url.host, url.port) != (origin.scheme, origin.host, origin.port):
            logger.warning("internal_blocked host=%s scheme=%s", url.host, url.scheme)
            raise OutboundBlocked(f"internal request to {url.host!r} is not allowed")

    # Idle connections are dropped well before the service's own 5 s idle timeout, so a request
    # never lands on a socket the server is closing at that same moment.
    inner = transport or httpx.AsyncHTTPTransport(
        limits=httpx.Limits(max_connections=50, max_keepalive_connections=20, keepalive_expiry=INTERNAL_KEEPALIVE_SECONDS),
        trust_env=False,
    )
    return httpx.AsyncClient(
        base_url=base_url,
        follow_redirects=False,
        timeout=httpx.Timeout(timeout_seconds, connect=min(1.0, timeout_seconds)),
        event_hooks={"request": [only_that_service]},
        trust_env=False,
        transport=CappedTransport(inner, max_response_bytes),
    )


async def read_capped(response: httpx.Response, max_bytes: int) -> bytes:
    """Read a streamed body with a per-call cap tighter than the client-wide one."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            await response.aclose()
            raise ResponseTooLarge(f"response exceeds {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


async def start_client(allowed_hosts: list[str], timeout_seconds: float, max_response_bytes: int) -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = build_client(allowed_hosts, timeout_seconds, max_response_bytes)
    return _client


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def shared_client() -> httpx.AsyncClient:
    if _client is None:
        raise RuntimeError("outbound client not started; it is created in the app lifespan")
    return _client
