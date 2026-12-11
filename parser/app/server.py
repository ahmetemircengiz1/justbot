"""The supervisor: one job at a time from the worker over the sandbox network (ARC-010).

Deliberately synchronous and sequential. One document is in the sandbox at a
time, so a child that a hostile document took over finds no other
institution's bytes in memory or on disk. After every job the child's process
group is killed, its temporary directory removed and, in the container, every
other stray process killed too, before the next connection is accepted. The
supervisor holds the listening port for its whole life, so a child cannot
take it over, and marks itself non-dumpable so a child cannot attach to it.

A request must arrive in full within `PARSER_READ_TIMEOUT_SECONDS`; a header
that is malformed is answered `internal`, a body over the input cap
`too_large` without parsing it (what the peer still sends is discarded). A connection that closes without a header (a
health check) is simply dropped.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from typing import Any

from app.config import Settings, from_environment
from app.logging_setup import configure_logging
from app.protocol import MAX_HEADER_BYTES, ProtocolError, decode_header, encode_header, parse_request
from app.runner import CHILD_COMMAND, forbid_ptrace, reap_strays, run_child

logger = logging.getLogger("parser")


class _Closed(Exception):
    """The peer went away or was too slow; nothing to answer."""


class Server:
    def __init__(self, settings: Settings, *, host: str = "0.0.0.0", command: tuple[str, ...] = CHILD_COMMAND) -> None:
        self._settings = settings
        self._host = host
        self._command = command
        self._socket: socket.socket | None = None

    def bind(self) -> int:
        self._socket = socket.create_server((self._host, self._settings.port), backlog=32)
        return self._socket.getsockname()[1]

    def serve_forever(self, stop: threading.Event | None = None) -> None:
        assert self._socket is not None
        self._socket.settimeout(0.5)
        while stop is None or not stop.is_set():
            try:
                connection, _ = self._socket.accept()
            except TimeoutError:
                continue
            with connection:
                try:
                    self.handle(connection)
                except Exception as error:  # noqa: BLE001 - one bad job must not stop the service
                    logger.error("parser_handle_failed error=%s", type(error).__name__)  # no traceback: it may quote the document

    def close(self) -> None:
        if self._socket is not None:
            self._socket.close()

    def handle(self, connection: socket.socket) -> None:
        try:
            self._handle(connection)
        except (_Closed, OSError):
            return  # the worker went away or was too slow; it treats that as a failed job

    def _handle(self, connection: socket.socket) -> None:
        limits = self._settings.limits
        reader = _Reader(connection, time.monotonic() + self._settings.read_timeout_seconds)
        _send(connection, {"ready": True})  # the worker's time limit for this job starts now
        line = reader.line()
        if line is None:
            return
        try:
            op, kind, size = parse_request(decode_header(line), limits.max_input_bytes)
        except ProtocolError:
            logger.warning("parser_bad_request")
            _send(connection, {"ok": False, "code": "internal"})
            reader.drain()
            return
        if op == "ping":
            _send(connection, {"ok": True, "pong": True})
            return
        if op == "too_large":
            logger.info("parser_job kind=%s bytes=%d code=too_large", kind, size)
            _send(connection, {"ok": False, "code": "too_large"})
            reader.drain()
            return
        assert kind is not None
        data = reader.exact(size)
        started = time.monotonic()
        try:
            outcome = run_child(kind, data, limits, self._settings.work_root, self._command)
        finally:
            del data
            if self._settings.reap_strays:
                strays = reap_strays()
                if strays:
                    logger.warning("parser_strays_killed count=%d", strays)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.info("parser_job kind=%s bytes=%d code=%s ms=%d", kind, size, outcome.code or "ok", elapsed_ms)
        body = None if outcome.document is None else _encode_document(outcome.document)
        if body is None:
            _send(connection, {"ok": False, "code": outcome.code or "internal"})
        else:
            _send(connection, {"ok": True, "size": len(body)}, body)


def _encode_document(document: dict[str, Any]) -> bytes | None:
    """UTF-8 JSON of a checked document; None if it cannot be encoded (answered `internal`)."""
    try:
        return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (UnicodeEncodeError, ValueError, RecursionError):
        logger.warning("parser_unencodable_result")
        return None


class _Reader:
    """Buffered reads from the connection under one deadline for the whole request."""

    def __init__(self, connection: socket.socket, deadline: float) -> None:
        self._connection = connection
        self._deadline = deadline
        self._buffer = bytearray()

    def _fill(self, limit: int) -> bool:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise _Closed()
        self._connection.settimeout(remaining)
        try:
            chunk = self._connection.recv(limit)
        except OSError:  # includes TimeoutError
            raise _Closed() from None
        self._buffer += chunk
        return bool(chunk)

    def line(self) -> bytes | None:
        """The header line; None when the peer closed before sending anything."""
        while True:
            newline = self._buffer.find(b"\n")
            if newline != -1:
                line = bytes(self._buffer[: newline + 1])
                del self._buffer[: newline + 1]
                return line
            if len(self._buffer) > MAX_HEADER_BYTES:
                return bytes(self._buffer[: MAX_HEADER_BYTES + 1])  # decode_header refuses it
            if not self._fill(MAX_HEADER_BYTES + 1):
                if self._buffer:
                    raise _Closed()
                return None

    def drain(self) -> None:
        """After an early answer: stop sending and discard what the peer still sends, until it
        closes or the request deadline passes. Closing with unread data would reset the
        connection and could lose the answer on the peer's side."""
        self._connection.shutdown(socket.SHUT_WR)
        self._buffer.clear()
        try:
            while self._fill(1024 * 1024):
                self._buffer.clear()
        except _Closed:
            pass

    def exact(self, size: int) -> bytearray:
        """The body, handed over without a copy: the reader keeps nothing of it."""
        while len(self._buffer) < size:
            if not self._fill(min(1024 * 1024, size - len(self._buffer))):
                raise _Closed()
        if len(self._buffer) > size:
            raise _Closed()  # more than announced
        body, self._buffer = self._buffer, bytearray()
        return body


def _send(connection: socket.socket, fields: dict[str, Any], body: bytes = b"") -> None:
    connection.settimeout(30)
    connection.sendall(encode_header(fields) + body)


def main() -> None:
    configure_logging()
    settings = from_environment()
    forbid_ptrace()
    os.makedirs(settings.work_root, exist_ok=True)
    server = Server(settings)
    port = server.bind()
    logger.info("parser_listening port=%d timeout_s=%d memory_mb=%d", port, settings.limits.timeout_seconds, settings.limits.memory_bytes // (1024 * 1024))
    server.serve_forever()


if __name__ == "__main__":
    main()
