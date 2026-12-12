"""HTTP front of the reranker: internal network only, shared secret on every scoring call.

- `GET /health`: 200 once the model is loaded (no secret: it says nothing else).
- `POST /rerank`: `Authorization: Bearer <RERANKER_SECRET>` (constant-time compare), a JSON body
  with Content-Length (no chunked bodies) up to the cap, validated by `protocol.parse_request`.

The model runs one request at a time. A request that cannot get the model within
`busy_wait_ms` is answered 503 `busy` at once: the caller has a 400 ms budget (RAG-041) and
falls back to the fusion order, so queueing would only produce answers nobody waits for.
Errors are fixed codes; no input text is ever echoed or logged.
"""

from __future__ import annotations

import hmac
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.config import Settings
from app.protocol import BadRequest, parse_request
from app.scorer import Scorer

logger = logging.getLogger("reranker")


class RerankServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, settings: Settings, scorer: Scorer, host: str = "0.0.0.0") -> None:
        self.settings = settings
        self.scorer = scorer
        self.model_lock = threading.Lock()
        self.expected = f"Bearer {settings.secret}".encode()
        super().__init__((host, settings.port), Handler)


class Handler(BaseHTTPRequestHandler):
    server: RerankServer
    protocol_version = "HTTP/1.1"

    def version_string(self) -> str:
        return "reranker"  # no Python or library versions in the Server header

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(self.server.settings.read_timeout_seconds)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass  # the default access log would print the request line; events are logged below

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path != "/health":
            self._send(404, {"error": "not_found"})
            return
        self._send(200, {"status": "ok"})

    def do_POST(self) -> None:  # noqa: N802
        received = time.monotonic()
        if self.path != "/rerank":
            self._send(404, {"error": "not_found"})
            return
        given = (self.headers.get("Authorization") or "").encode()
        if not hmac.compare_digest(given, self.server.expected):
            logger.warning("rerank_unauthorized")
            self.close_connection = True
            self._send(401, {"error": "unauthorized"})
            return
        settings = self.server.settings
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            self._send(411, {"error": "length_required"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self.close_connection = True
            self._send(411, {"error": "length_required"})
            return
        if length < 0 or length > settings.max_body_bytes:
            self.close_connection = True  # the body is not read
            self._send(413, {"error": "too_large"})
            return
        try:
            body = self.rfile.read(length)
        except TimeoutError:
            self.close_connection = True
            return
        try:
            request = parse_request(body, settings)
        except BadRequest as refused:
            self._send(400, {"error": refused.code})
            return
        deadline = received + request.budget_ms / 1000 if request.budget_ms is not None else None
        if not self.server.model_lock.acquire(timeout=settings.busy_wait_ms / 1000):
            logger.warning("rerank_busy")
            self._send(503, {"error": "busy"})
            return
        started = time.perf_counter()
        scores: list[float] = []
        try:
            for start in range(0, len(request.passages), settings.batch_size):
                if deadline is not None and time.monotonic() >= deadline:
                    break  # the caller has stopped waiting: free the model for the next one
                batch = request.passages[start : start + settings.batch_size]
                scores.extend(self.server.scorer.score(request.query, batch))
        except Exception as error:  # the model failed: a code, never the message
            logger.error("rerank_failed error=%s", type(error).__name__)
            self._send(500, {"error": "internal"})
            return
        finally:
            self.server.model_lock.release()
        if len(scores) < len(request.passages):
            logger.warning("rerank_deadline passages=%d scored=%d", len(request.passages), len(scores))
            self._send(504, {"error": "deadline"})
            return
        logger.info("rerank_done passages=%d ms=%d", len(request.passages), int((time.perf_counter() - started) * 1000))
        self._send(200, {"scores": [float(s) for s in scores]})


def main() -> None:
    from app.config import from_environment
    from app.logging_setup import configure_logging
    from app.scorer import OnnxScorer

    configure_logging()
    settings = from_environment()
    scorer = OnnxScorer(settings.model_dir, threads=settings.threads, max_tokens=settings.max_tokens)
    server = RerankServer(settings, scorer)
    logger.info("reranker_ready port=%d", settings.port)
    server.serve_forever()


if __name__ == "__main__":
    main()
