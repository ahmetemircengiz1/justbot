# covers: ARC-010, ING-012
"""The worker's parser client against a fake sandbox on 127.0.0.1, and a job that the sandbox fails."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest

from app.services.content.job_states import JobFailure
from app.services.content.jobs import JobRunner, StageContext
from app.services.content.parser_client import ParserClient, ParserUnavailable
from tests.test_jobs import POLICY, Recorder, job_row, new_job

Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]

DOCUMENT = {
    "blocks": [{"type": "paragraph", "level": None, "text": "Merhaba", "page": None, "attrs": {}}],
    "meta": {"pages": None},
}


READY = b'{"v":1,"ready":true}' + bytes([10])


def answer(fields: dict) -> bytes:
    return json.dumps({"v": 1, **fields}).encode() + b"\n"


def document_answer(document: object = DOCUMENT) -> bytes:
    body = json.dumps(document).encode()
    return answer({"ok": True, "size": len(body)}) + body


class FakeSandbox:
    def __init__(self) -> None:
        self.requests: list[tuple[dict, bytes]] = []
        self.handler: Handler | None = None
        self.port = 0
        self.active = 0
        self.max_active = 0
        self.ready: bytes = READY
        self.ready_delay = 0.0

    def replying(self, payload: bytes, *, delay: float = 0) -> None:
        async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            line = await reader.readline()
            if not line:
                return  # the client gave up before sending
            header = json.loads(line)
            body = await reader.readexactly(header.get("size", 0))
            self.requests.append((header, body))
            await asyncio.sleep(delay)
            writer.write(payload)
            await writer.drain()

        self.handler = handler

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(self.ready_delay)  # another job is running in the sandbox
            writer.write(self.ready)
            await writer.drain()
            assert self.handler is not None
            await self.handler(reader, writer)
        finally:
            self.active -= 1
            writer.close()


@pytest.fixture
async def sandbox() -> AsyncIterator[FakeSandbox]:
    fake = FakeSandbox()
    server = await asyncio.start_server(fake._serve, "127.0.0.1", 0)
    fake.port = server.sockets[0].getsockname()[1]
    async with server:
        yield fake
        server.close()


def client(port: int, **overrides) -> ParserClient:
    options = {"timeout_seconds": 5, "max_input_bytes": 1024, "max_output_bytes": 4096, **overrides}
    return ParserClient("127.0.0.1", port, **options)


async def test_parse_round_trip(sandbox):
    sandbox.replying(document_answer())
    parsed = await client(sandbox.port).parse("txt", "Merhaba".encode())
    assert parsed.blocks == DOCUMENT["blocks"] and parsed.meta == {"pages": None}
    assert sandbox.requests == [({"v": 1, "op": "parse", "kind": "txt", "size": 7}, b"Merhaba")]


@pytest.mark.parametrize("code", ["parse_timeout", "too_large", "encrypted_pdf", "archive_bomb", "empty_document", "corrupt_document", "internal"])
async def test_sandbox_codes_fail_the_job_with_that_code(sandbox, code):
    sandbox.replying(answer({"ok": False, "code": code}))
    with pytest.raises(JobFailure) as failure:
        await client(sandbox.port).parse("pdf", b"%PDF-1.7")
    assert failure.value.code == code


@pytest.mark.parametrize(
    "payload",
    [
        answer({"ok": False, "code": "injection_flagged"}),  # a warning, never a sandbox answer
        answer({"ok": False, "code": "disk full at /var/x"}),
        answer({"ok": False, "code": "internal", "detail": "x"}),
        answer({"ok": True}),
        answer({"ok": True, "size": -1}),
        answer({"ok": True, "size": True}),
        answer({"ok": True, "size": 4097}),
        answer({"ok": "yes", "size": 2}) + b"{}",
        json.dumps({"v": 2, "ok": True, "size": 2}).encode() + b"\n{}",
        b"not json\n",
        b"[1]\n",
        b"x" * 5000 + b"\n",
        document_answer({"blocks": [{"type": "script"}], "meta": {}}),
        document_answer([]),
        answer({"ok": True, "size": 3}) + b"{{{",
        answer({"ok": True, "size": 2}) + b"\xff\xfe",
        document_answer() + b"trailing",
    ],
)
async def test_untrusted_answers_fail_the_job_as_internal(sandbox, payload):
    sandbox.replying(payload)
    with pytest.raises(JobFailure) as failure:
        await client(sandbox.port).parse("txt", b"x")
    assert failure.value.code == "internal"


@pytest.mark.parametrize("payload", [b"", answer({"ok": True, "size": 100}) + b"{}", b'{"v":1,"ok"'])
async def test_a_dropped_connection_is_retryable(sandbox, payload):
    sandbox.replying(payload)
    with pytest.raises(ParserUnavailable):
        await client(sandbox.port).parse("txt", b"x")


async def test_an_unreachable_sandbox_is_retryable():
    with pytest.raises(ParserUnavailable):
        await client(1).parse("txt", b"x")  # nothing listens on port 1


async def test_no_answer_within_the_limit_is_a_timeout(sandbox, monkeypatch):
    import app.services.content.parser_client as module

    monkeypatch.setattr(module, "TRANSFER_MARGIN_SECONDS", 0)
    sandbox.replying(document_answer(), delay=5)
    with pytest.raises(JobFailure) as failure:
        await client(sandbox.port, timeout_seconds=1).parse("txt", b"x")
    assert failure.value.code == "parse_timeout"


async def test_input_over_the_cap_is_refused_before_sending(sandbox):
    sandbox.replying(document_answer())
    with pytest.raises(JobFailure) as failure:
        await client(sandbox.port).parse("txt", b"x" * 1025)
    assert failure.value.code == "too_large"
    assert sandbox.requests == []


async def test_unknown_kind_is_a_programming_error(sandbox):
    with pytest.raises(ValueError):
        await client(sandbox.port).parse("exe", b"x")


async def test_one_document_at_a_time(sandbox):
    sandbox.replying(document_answer(), delay=0.05)
    shared = client(sandbox.port)
    results = await asyncio.gather(*(shared.parse("txt", b"x") for _ in range(4)))
    assert len(results) == 4 and sandbox.max_active == 1


@pytest.mark.db
async def test_a_job_whose_sandbox_overran_ends_failed_with_the_code(app_db, superuser_conn, sandbox):
    """ING-012: an overrun ends the job `failed` with an understandable code; the next job still runs."""
    shared = client(sandbox.port)

    async def parsing(ctx: StageContext) -> None:
        await shared.parse("pdf", b"%PDF-1.7")

    sandbox.replying(answer({"ok": False, "code": "parse_timeout"}))
    iid, job = await new_job(app_db, superuser_conn)
    assert await JobRunner(app_db, Recorder().handlers(parsing=parsing), POLICY).run(iid, job) == "failed"
    row = await job_row(superuser_conn, job)
    assert (row["state"], row["error_code"], row["locked_until"]) == ("failed", "parse_timeout", None)

    sandbox.replying(document_answer())
    iid, job = await new_job(app_db, superuser_conn)
    assert await JobRunner(app_db, Recorder().handlers(parsing=parsing), POLICY).run(iid, job) == "done"


@pytest.mark.db
async def test_an_unavailable_sandbox_retries_the_job(app_db, superuser_conn, sandbox):
    shared = client(sandbox.port)

    async def parsing(ctx: StageContext) -> None:
        await shared.parse("txt", b"x")

    sandbox.replying(b"")
    iid, job = await new_job(app_db, superuser_conn)
    assert await JobRunner(app_db, Recorder().handlers(parsing=parsing), POLICY).run(iid, job) == "queued"
    row = await job_row(superuser_conn, job)
    assert (row["state"], row["error_code"], row["attempts"]) == ("queued", None, 1)


async def test_waiting_for_the_sandbox_does_not_count_against_the_job(sandbox, monkeypatch):
    import app.services.content.parser_client as module

    monkeypatch.setattr(module, "TRANSFER_MARGIN_SECONDS", 0)
    sandbox.ready_delay = 1.5  # longer than the job's whole limit below
    sandbox.replying(document_answer())
    parsed = await client(sandbox.port, timeout_seconds=1).parse("txt", b"x")
    assert parsed.blocks == DOCUMENT["blocks"]


async def test_a_sandbox_that_never_frees_up_is_retryable(sandbox, monkeypatch):
    import app.services.content.parser_client as module

    monkeypatch.setattr(module, "QUEUE_WAIT_SECONDS", 0.2)
    sandbox.ready_delay = 2
    sandbox.replying(document_answer())
    with pytest.raises(ParserUnavailable):
        await client(sandbox.port).parse("txt", b"x")


@pytest.mark.parametrize(
    "ready",
    [
        b'{"v":1,"ready":false}' + bytes([10]),
        b'{"v":1,"ready":true,"x":1}' + bytes([10]),
        b'{"v":true,"ready":true}' + bytes([10]),
        b'{"v":1.0,"ready":true}' + bytes([10]),
        b"junk" + bytes([10]),
        b'{"v":1,"ok":true,"size":2}' + bytes([10]),
    ],
)
async def test_a_bad_ready_line_is_internal(sandbox, ready):
    sandbox.ready = ready
    sandbox.replying(document_answer())
    with pytest.raises(JobFailure) as failure:
        await client(sandbox.port).parse("txt", b"x")
    assert failure.value.code == "internal"
    assert sandbox.requests == []  # nothing was sent to a sandbox that did not say ready


@pytest.mark.parametrize("version", ["true", "1.0"])
async def test_answer_version_must_be_the_integer_one(sandbox, version):
    sandbox.replying(('{"v":' + version + ',"ok":false,"code":"internal"}').encode() + bytes([10]))
    with pytest.raises(JobFailure) as failure:
        await client(sandbox.port).parse("txt", b"x")
    assert failure.value.code == "internal"


async def test_lone_surrogates_in_the_answer_are_internal(sandbox):
    escaped = chr(92) + "ud800"
    body = ('{"blocks":[{"type":"paragraph","level":null,"text":"' + escaped + '","page":null,"attrs":{}}],"meta":{}}').encode()
    sandbox.replying(answer({"ok": True, "size": len(body)}) + body)
    with pytest.raises(JobFailure) as failure:
        await client(sandbox.port).parse("txt", b"x")
    assert failure.value.code == "internal"
