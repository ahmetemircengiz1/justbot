"""Socket-level network lock for the non-live suite (ARC-001, CON-032).

Blocks DNS resolution of non-local names and connects to non-loopback
addresses, for blocking sockets and both asyncio loop flavours (selector and
Windows proactor). Every blocked attempt is recorded, so the test fails even
if the code under test swallows the exception.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Callable
from typing import Any


class NetworkBlocked(OSError):
    """A test tried to reach the network."""


LOCAL_NAMES = frozenset({"localhost", "localhost.localdomain", "testserver", "t"})


def _is_local_host(host: Any) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    host = str(host).strip("[]").lower()
    if host in LOCAL_NAMES or host == "":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _is_local_address(address: Any) -> bool:
    if isinstance(address, (str, bytes)):  # AF_UNIX path
        return True
    if isinstance(address, tuple) and address:
        return _is_local_host(address[0])
    return False


class NetworkLock:
    def __init__(self) -> None:
        self.attempts: list[str] = []
        self._saved: list[tuple[Any, str, Any]] = []

    def _block(self, what: str) -> NetworkBlocked:
        self.attempts.append(what)
        return NetworkBlocked(f"network access blocked in tests: {what}")

    def _patch(self, owner: Any, name: str, factory: Callable[[Any], Any]) -> None:
        original = getattr(owner, name)
        self._saved.append((owner, name, original))
        setattr(owner, name, factory(original))

    def install(self) -> None:
        lock = self

        def guard_connect(original):
            def connect(sock, address, *args, **kwargs):
                if not _is_local_address(address):
                    raise lock._block(f"connect {address!r}")
                return original(sock, address, *args, **kwargs)

            return connect

        def guard_getaddrinfo(original):
            def getaddrinfo(host, *args, **kwargs):
                if not _is_local_host(host):
                    raise lock._block(f"resolve {host!r}")
                return original(host, *args, **kwargs)

            return getaddrinfo

        def guard_create_connection(original):
            def create_connection(address, *args, **kwargs):
                if not _is_local_address(address):
                    raise lock._block(f"create_connection {address!r}")
                return original(address, *args, **kwargs)

            return create_connection

        def guard_sock_connect(original):
            async def sock_connect(loop, sock, address):
                if not _is_local_address(address):
                    raise lock._block(f"sock_connect {address!r}")
                return await original(loop, sock, address)

            return sock_connect

        self._patch(socket.socket, "connect", guard_connect)
        self._patch(socket.socket, "connect_ex", guard_connect)
        self._patch(socket, "getaddrinfo", guard_getaddrinfo)
        self._patch(socket, "create_connection", guard_create_connection)
        loop_classes = [asyncio.selector_events.BaseSelectorEventLoop]
        if hasattr(asyncio, "proactor_events"):
            loop_classes.append(asyncio.proactor_events.BaseProactorEventLoop)
        for cls in loop_classes:
            if "sock_connect" in vars(cls):
                self._patch(cls, "sock_connect", guard_sock_connect)

    def uninstall(self) -> None:
        while self._saved:
            owner, name, original = self._saved.pop()
            setattr(owner, name, original)
