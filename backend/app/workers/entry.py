"""Worker process entry point for the taskiq CLI.

Configures logging at import, so even the process manager (which runs before
any worker startup hook) logs JSON through redaction. The worker runs with
`--no-configure-logging` so taskiq does not install its own plain handler.
"""

from __future__ import annotations

from app.config import get_settings
from app.logging_setup import configure_logging
from app.workers.broker import broker

configure_logging(get_settings().log_level)

__all__ = ["broker"]
