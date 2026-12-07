"""Task definitions. Real tasks (ingestion, crawl, retention) arrive with M3+."""

from __future__ import annotations

import logging

from app.workers.broker import broker

logger = logging.getLogger(__name__)


@broker.task(task_name="justbot.heartbeat")
async def heartbeat(sequence: int) -> int:
    """Liveness probe for the queue: echoes its input. Idempotent."""
    logger.info("worker_heartbeat sequence=%d", sequence)
    return sequence
