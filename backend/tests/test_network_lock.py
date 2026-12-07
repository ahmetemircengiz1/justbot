# covers: ARC-001, CON-032
"""The non-live suite cannot reach the network."""

from __future__ import annotations

import socket

import httpx
import pytest

from tests.network_lock import NetworkBlocked

pytestmark = pytest.mark.network_lock_probe


def test_blocking_socket_to_public_ip_is_blocked(network_lock) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(NetworkBlocked):
            sock.connect(("1.1.1.1", 443))
    finally:
        sock.close()
    assert network_lock.attempts


def test_dns_resolution_is_blocked(network_lock) -> None:
    with pytest.raises(NetworkBlocked):
        socket.getaddrinfo("example.com", 443)


async def test_real_async_http_client_is_blocked(network_lock) -> None:
    from app.services.http import build_client

    client = build_client(["example.com"], 2, 1000)
    async with client:
        with pytest.raises((NetworkBlocked, httpx.ConnectError)):
            await client.get("https://example.com/")
    assert any("example.com" in a for a in network_lock.attempts)


async def test_async_connect_to_public_ip_is_blocked(network_lock) -> None:
    import asyncio

    with pytest.raises((NetworkBlocked, OSError)):
        await asyncio.open_connection("93.184.215.14", 80)
    assert network_lock.attempts


def test_loopback_is_allowed(network_lock) -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        client.connect(server.getsockname())
    finally:
        client.close()
        server.close()
    assert network_lock.attempts == []


def test_swallowed_attempt_still_fails_the_test(pytester: pytest.Pytester) -> None:
    from pathlib import Path

    backend = Path(__file__).resolve().parents[1]
    pytester.makeconftest(
        f"""
import sys
sys.path.insert(0, {str(backend)!r})
pytest_plugins = []
from tests.conftest import network_lock  # noqa: F401
"""
    )
    pytester.makepyfile(
        """
import socket

def test_swallows():
    try:
        socket.getaddrinfo("example.com", 443)
    except OSError:
        pass
"""
    )
    pytester.makeini(
        """
[pytest]
asyncio_default_fixture_loop_scope = function
"""
    )
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=1, errors=1)  # the body passes; the lock fails it at teardown
    result.stdout.fnmatch_lines(["*test attempted network access*example.com*"])


@pytest.mark.parametrize("call", ["gethostbyname", "gethostbyname_ex", "gethostbyaddr"])
def test_legacy_resolvers_are_blocked(network_lock, call: str) -> None:
    with pytest.raises(NetworkBlocked):
        getattr(socket, call)("example.com")


def test_udp_send_is_blocked(network_lock) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(NetworkBlocked):
            sock.sendto(b"\x00", ("8.8.8.8", 53))
    finally:
        sock.close()


async def test_datagram_endpoint_is_blocked(network_lock) -> None:
    import asyncio

    loop = asyncio.get_running_loop()
    with pytest.raises(NetworkBlocked):
        await loop.create_datagram_endpoint(asyncio.DatagramProtocol, remote_addr=("8.8.8.8", 53))


def test_configured_infrastructure_host_is_allowed() -> None:
    from tests.network_lock import NetworkLock, _is_local_address, _is_local_host

    lock = NetworkLock(allowed_hosts=("Postgres", "127.0.0.1"))  # not installed: checks the allowlist only
    assert _is_local_host("postgres", lock.extra)
    assert _is_local_address(("postgres", 5432), lock.extra)
    assert not _is_local_host("generativelanguage.googleapis.com", lock.extra)
    assert not _is_local_address(("8.8.8.8", 53), lock.extra)
