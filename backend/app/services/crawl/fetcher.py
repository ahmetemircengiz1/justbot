"""The crawler's own HTTP client (SEC-081): the one exception to the outbound allowlist.

A fetch resolves the host itself, checks every address, and connects to a checked address with the
site's name in `Host` and in the TLS handshake (the certificate is verified against the name). The
name is never resolved a second time, so an answer that changes in between (DNS rebinding) has no
effect. Redirects are followed by hand, each hop through the same checks. Nothing is kept between
requests: no cookies, no connections (a kept TLS connection belongs to one name, but would be
reused by address), no credentials.
"""

from __future__ import annotations

import asyncio
import socket
import zlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass

import httpx

from app.services.crawl.guard import Address, FetchBlocked, check_addresses, check_url, fold_dotted_capital_i

USER_AGENT = "justbot/1.0 (+crawler; robots.txt user-agent: justbot)"
MAX_REDIRECTS = 5
MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_FILE_BYTES = 25 * 1024 * 1024
TIMEOUT_SECONDS = 15.0  # connecting, and each read
TOTAL_SECONDS = 60.0  # the whole fetch with its redirects: a site that drips bytes holds nothing
_HTML_TYPES = ("text/html", "application/xhtml+xml")
_REDIRECTS = (301, 302, 303, 307, 308)

Resolver = Callable[[str, int], Awaitable[Sequence[str]]]


class FetchFailed(Exception):
    """The site did not answer usefully (network, timeout, too large); may pass by itself."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Fetched:
    url: str  # after redirects
    status: int
    content_type: str  # lower case, without parameters
    body: bytes
    headers: Mapping[str, str]


async def system_resolver(host: str, port: int) -> Sequence[str]:
    loop = asyncio.get_running_loop()
    try:
        found = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        raise FetchFailed("dns") from None
    return [str(entry[4][0]) for entry in found]


def inflate(data: bytes, limit: int) -> bytes:
    """A gzip or zlib body, never longer than `limit`."""
    engine = zlib.decompressobj(wbits=zlib.MAX_WBITS | 32)
    try:
        out = engine.decompress(data, limit + 1)
    except zlib.error:
        raise FetchFailed("encoding") from None
    if len(out) > limit:
        raise FetchFailed("too_large")
    if not engine.eof:
        raise FetchFailed("encoding")
    return out


class Fetcher:
    """`client` is `http.build_crawl_client`'s; `resolve` is replaced in tests."""

    def __init__(self, client: httpx.AsyncClient, resolve: Resolver = system_resolver) -> None:
        self._client = client
        self._resolve = resolve

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get(
        self, url: str, domain: str, *, headers: Mapping[str, str] | None = None, max_file_bytes: int = MAX_FILE_BYTES
    ) -> Fetched:
        """Fetch a URL of `domain`. `FetchBlocked` when the policy refuses it or a redirect,
        `FetchFailed` when the site does not answer; any status is returned as it is."""
        try:
            async with asyncio.timeout(TOTAL_SECONDS):
                target = check_url(url, domain)
                for _ in range(MAX_REDIRECTS + 1):
                    answer = await self._once(target, headers or {}, max_file_bytes)
                    location = answer.headers.get("location")
                    if answer.status not in _REDIRECTS or not location:
                        return answer
                    try:
                        following = str(target.join(fold_dotted_capital_i(location)))
                    except (httpx.InvalidURL, UnicodeError, ValueError):
                        raise FetchBlocked("url") from None
                    target = check_url(following, domain)
                raise FetchFailed("redirects")
        except TimeoutError:
            raise FetchFailed("timeout") from None

    async def _once(self, url: httpx.URL, headers: Mapping[str, str], max_file_bytes: int) -> Fetched:
        host = url.raw_host.decode("ascii")
        port = url.port or (443 if url.scheme == "https" else 80)
        addresses = check_addresses(await self._resolve(host, port))
        last: Exception = FetchFailed("connect")
        for address in addresses:
            try:
                return await self._request(url, host, address, headers, max_file_bytes)
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                last = error
            except httpx.TimeoutException:
                raise FetchFailed("timeout") from None
            except (httpx.HTTPError, httpx.InvalidURL, UnicodeError, ValueError):
                raise FetchFailed("protocol") from None
        raise FetchFailed("connect") from last

    async def _request(
        self, url: httpx.URL, host: str, address: Address, headers: Mapping[str, str], max_file_bytes: int
    ) -> Fetched:
        pinned = url.copy_with(host=str(address))
        default_port = url.port is None
        request = self._client.build_request(
            "GET",
            pinned,
            headers={
                **headers,
                "Host": host if default_port else f"{host}:{url.port}",
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/pdf,application/xml;q=0.9,*/*;q=0.5",
                "Accept-Encoding": "identity",
                "Connection": "close",
            },
            extensions={"sni_hostname": host},
        )
        response = await self._client.send(request, stream=True)
        try:
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if response.status_code in _REDIRECTS or response.status_code == 304:
                body = b""
            else:
                limit = MAX_PAGE_BYTES if content_type in _HTML_TYPES or not content_type else max_file_bytes
                body = await self._read(response, limit)
            return Fetched(
                url=str(url),
                status=response.status_code,
                content_type=content_type,
                body=body,
                headers={k.lower(): v for k, v in response.headers.items()},
            )
        finally:
            await response.aclose()

    @staticmethod
    async def _read(response: httpx.Response, limit: int) -> bytes:
        """The raw body under the cap. A site that compresses without being asked is inflated
        here, under the same cap; the client never inflates by itself."""
        declared = response.headers.get("content-length", "")
        if declared.isascii() and declared.isdigit() and int(declared[:20]) > limit:
            raise FetchFailed("too_large")
        parts: list[bytes] = []
        total = 0
        async for part in response.aiter_raw():
            total += len(part)
            if total > limit:
                raise FetchFailed("too_large")
            parts.append(part)
        body = b"".join(parts)
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding in ("", "identity"):
            return body
        if encoding in ("gzip", "x-gzip", "deflate"):
            return await asyncio.to_thread(inflate, body, limit)
        raise FetchFailed("encoding")
