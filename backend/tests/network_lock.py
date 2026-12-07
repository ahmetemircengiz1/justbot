"""Socket-level network lock for the non-live suite (ARC-001, CON-032).

Blocks name resolution of non-local names (getaddrinfo, gethostbyname*,
gethostbyaddr, getnameinfo), TCP connects and UDP sends to non-loopback
addresses, for blocking sockets, both asyncio loop flavours (selector and
Windows proactor) and datagram endpoints. Every blocked attempt is recorded,
so the test fails even if the code under test swallows the exception.

`allowed_hosts` adds infrastructure the suite legitimately uses (the
configured Postgres/Redis host, e.g. `postgres` inside compose); their
addresses are resolved once, before the lock is installed.
Not covered: alternative event loops (uvloop); pytest-asyncio uses the
standard asyncio loop.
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


def _is_local_host(host: Any, extra: frozenset[str] = frozenset()) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    host = str(host).strip("[]").lower()
    if host in LOCAL_NAMES or host == "" or host in extra:
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _is_local_address(address: Any, extra: frozenset[str] = frozenset()) -> bool:
    if address is None or isinstance(address, (str, bytes)):  # unconnected or AF_UNIX path
        return True
    if isinstance(address, tuple) and address:
        return _is_local_host(address[0], extra)
    return False


class NetworkLock:
    def __init__(self, allowed_hosts: tuple[str, ...] = ()) -> None:
        self.attempts: list[str] = []
        self._saved: list[tuple[Any, str, Any]] = []
        names = {h.lower() for h in allowed_hosts if h}
        addresses: set[str] = set()
        for host in names:
            try:
                addresses.update(str(info[4][0]) for info in socket.getaddrinfo(host, None))
            except OSError:
                pass
        self.extra = frozenset(names | addresses)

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
                if not _is_local_address(address, lock.extra):
                    raise lock._block(f"connect {address!r}")
                return original(sock, address, *args, **kwargs)

            return connect

        def guard_getaddrinfo(original):
            def getaddrinfo(host, *args, **kwargs):
                if not _is_local_host(host, lock.extra):
                    raise lock._block(f"resolve {host!r}")
                return original(host, *args, **kwargs)

            return getaddrinfo

        def guard_create_connection(original):
            def create_connection(address, *args, **kwargs):
                if not _is_local_address(address, lock.extra):
                    raise lock._block(f"create_connection {address!r}")
                return original(address, *args, **kwargs)

            return create_connection

        def guard_sock_connect(original):
            async def sock_connect(loop, sock, address):
                if not _is_local_address(address, lock.extra):
                    raise lock._block(f"sock_connect {address!r}")
                return await original(loop, sock, address)

            return sock_connect

        def guard_by_host(original, label):
            def wrapper(host, *args, **kwargs):
                if not _is_local_host(host, lock.extra):
                    raise lock._block(f"{label} {host!r}")
                return original(host, *args, **kwargs)

            return wrapper

        def guard_getnameinfo(original):
            def getnameinfo(sockaddr, *args, **kwargs):
                if not _is_local_address(sockaddr, lock.extra):
                    raise lock._block(f"getnameinfo {sockaddr!r}")
                return original(sockaddr, *args, **kwargs)

            return getnameinfo

        def guard_sendto(original):
            def sendto(sock, data, *args):
                address = args[-1] if args else None
                if not _is_local_address(address, lock.extra):
                    raise lock._block(f"sendto {address!r}")
                return original(sock, data, *args)

            return sendto

        def guard_sendmsg(original):
            def sendmsg(sock, buffers, *args):
                address = args[2] if len(args) >= 3 else None
                if not _is_local_address(address, lock.extra):
                    raise lock._block(f"sendmsg {address!r}")
                return original(sock, buffers, *args)

            return sendmsg

        def guard_datagram(original):
            async def create_datagram_endpoint(loop, protocol_factory, local_addr=None, remote_addr=None, **kwargs):
                if not _is_local_address(remote_addr, lock.extra):
                    raise lock._block(f"datagram {remote_addr!r}")
                return await original(loop, protocol_factory, local_addr=local_addr, remote_addr=remote_addr, **kwargs)

            return create_datagram_endpoint

        for name in ("gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
            self._patch(socket, name, lambda original, n=name: guard_by_host(original, n))
        self._patch(socket, "getnameinfo", guard_getnameinfo)
        self._patch(socket.socket, "sendto", guard_sendto)
        if hasattr(socket.socket, "sendmsg"):
            self._patch(socket.socket, "sendmsg", guard_sendmsg)
        self._patch(asyncio.base_events.BaseEventLoop, "create_datagram_endpoint", guard_datagram)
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
