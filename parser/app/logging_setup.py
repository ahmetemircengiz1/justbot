"""Single place that configures logging in the sandbox (CON-021, OPS-030).

One JSON object per line. The sandbox logs only event names with kinds,
sizes, codes and durations: never document text, never a traceback (an
exception message may quote the document).
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
                "level": record.levelname.lower(),
                "service": "parser",
                "event": record.getMessage(),
            },
            ensure_ascii=True,
        )


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
