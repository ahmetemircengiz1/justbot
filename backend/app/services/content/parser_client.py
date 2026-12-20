"""The worker's side of the parser-sandbox (ARC-010, ING-012; decision record 2026-12-11-parser-sandbox).

One request per connection over the internal `sandbox` network (protocol in
`parser/app/protocol.py`, whose constants are repeated here and locked by
`tests/test_property_parser_contract.py`):

    ready     {"v":1,"ready":true}\\n   (sent by the sandbox when it takes the connection)
    request   {"v":1,"op":"parse","kind":K,"size":N}\\n + N bytes
    response  {"v":1,"ok":true,"size":M}\\n + M bytes of JSON  |  {"v":1,"ok":false,"code":C}\\n

Outcomes for the job (the stage handler lets them propagate):
- the sandbox answers a user-facing code (`parse_timeout`, `too_large`,
  `encrypted_pdf`, ...) -> `JobFailure(code)`, the job fails for good;
- the sandbox's answer is not a valid result (it is untrusted) -> `JobFailure("internal")`;
- the sandbox does not answer within its own limit plus a transfer margin -> `JobFailure("parse_timeout")`;
- the sandbox cannot be reached or drops the connection -> `ParserUnavailable`,
  an ordinary error the job runner retries with backoff (and fails as
  `internal` once the attempts run out).

The sandbox parses one document at a time and takes the next connection only
when it is free; it says so with the ready line. The job's time limit starts
there, so waiting behind another worker's job never counts against it (a wait
longer than QUEUE_WAIT_SECONDS is `ParserUnavailable`, retried). A lock keeps
this worker process to one connection at a time as well.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

from app.services.content.job_states import JobFailure
from app.services.content.parsed import ParsedDocument, check_document
from app.services.crawl.page import PageInfo, check_page

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
MAX_HEADER_BYTES = 4096
KINDS = ("pdf", "docx", "txt", "md", "html", "note", "page")  # page: a crawled page's description
ERROR_CODES = (
    "unsupported_type",
    "too_large",
    "too_many_pages",
    "archive_bomb",
    "encrypted_pdf",
    "parse_timeout",
    "ocr_failed",
    "empty_document",
    "corrupt_document",
    "internal",
)
TRANSFER_MARGIN_SECONDS = 30
CONNECT_TIMEOUT_SECONDS = 10
QUEUE_WAIT_SECONDS = 600


class ParserUnavailable(Exception):
    """The sandbox could not be reached or dropped the connection; the job is retried."""


class ParserClient:
    def __init__(
        self,
        host: str,
        port: int,
        *,
        timeout_seconds: int,
        max_input_bytes: int,
        max_output_bytes: int,
    ) -> None:
        self._host = host
        self._port = port
        self._deadline_seconds = timeout_seconds + TRANSFER_MARGIN_SECONDS
        self._max_input = max_input_bytes
        self._max_output = max_output_bytes
        self._lock = asyncio.Lock()

    async def parse(self, kind: str, data: bytes) -> ParsedDocument:
        if kind not in KINDS or kind == "page":
            raise ValueError("unknown document kind")
        return await self._ask(kind, data, check_document)

    async def page(self, data: bytes) -> PageInfo:
        """A crawled page's title, links, dates and fingerprint (#153)."""
        return await self._ask("page", data, check_page)

    async def _ask[T](self, kind: str, data: bytes, check: Callable[[Any], T]) -> T:
        if len(data) > self._max_input:
            raise JobFailure("too_large")
        async with self._lock:
            reader, writer = await self._connect()
            try:
                async with asyncio.timeout(self._deadline_seconds):
                    body = await self._exchange(reader, writer, kind, data)
            except TimeoutError:
                logger.warning("parser_no_answer kind=%s bytes=%d", kind, len(data))
                raise JobFailure("parse_timeout") from None
            finally:
                await _close(writer)
        try:
            return check(json.loads(body))
        except (ValueError, UnicodeDecodeError, RecursionError):
            logger.warning("parser_bad_answer kind=%s", kind)
            raise JobFailure("internal") from None

    async def _connect(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """A connection the sandbox has taken (its ready line read); waiting in its queue is not
        part of the job's time."""
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_SECONDS):
                reader, writer = await asyncio.open_connection(self._host, self._port, limit=MAX_HEADER_BYTES + 1)
        except (OSError, TimeoutError):
            raise ParserUnavailable() from None
        try:
            async with asyncio.timeout(QUEUE_WAIT_SECONDS):
                line = await reader.readuntil(b"\n")
            answer = _decode(line)
            if set(answer) != {"v", "ready"} or answer["ready"] is not True:
                logger.warning("parser_bad_answer stage=ready")
                raise JobFailure("internal")
        except BaseException as error:
            await _close(writer)
            if isinstance(error, (TimeoutError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError)):
                raise ParserUnavailable() from None
            raise
        return reader, writer

    async def _exchange(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, kind: str, data: bytes
    ) -> bytes:
        try:
            header = json.dumps(
                {"v": PROTOCOL_VERSION, "op": "parse", "kind": kind, "size": len(data)}, separators=(",", ":")
            ).encode("ascii")
            writer.write(header + b"\n")
            writer.write(data)
            await writer.drain()
            if writer.can_write_eof():
                writer.write_eof()
            line = await reader.readuntil(b"\n")
            answer = _decode(line)
            if answer.get("ok") is False:
                code = answer.get("code")
                if code not in ERROR_CODES or set(answer) != {"v", "ok", "code"}:
                    logger.warning("parser_bad_answer kind=%s", kind)
                    raise JobFailure("internal")
                logger.info("parser_failed kind=%s code=%s", kind, code)
                raise JobFailure(code)
            size = answer.get("size")
            if answer.get("ok") is not True or set(answer) != {"v", "ok", "size"} or not _size_ok(size, self._max_output):
                logger.warning("parser_bad_answer kind=%s", kind)
                raise JobFailure("internal")
            body = await reader.readexactly(size)
            if await reader.read(1):
                logger.warning("parser_bad_answer kind=%s", kind)
                raise JobFailure("internal")  # more than announced
        except asyncio.LimitOverrunError:
            logger.warning("parser_bad_answer kind=%s", kind)
            raise JobFailure("internal") from None  # a header line longer than the protocol allows
        except (asyncio.IncompleteReadError, OSError):  # includes ConnectionError
            raise ParserUnavailable() from None
        return body


async def _close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:  # includes ConnectionError
        pass


def _size_ok(value: Any, cap: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= cap


def _decode(line: bytes) -> dict[str, Any]:
    try:
        answer = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        raise JobFailure("internal") from None
    if not isinstance(answer, dict) or type(answer.get("v")) is not int or answer["v"] != PROTOCOL_VERSION:
        raise JobFailure("internal")
    return answer
