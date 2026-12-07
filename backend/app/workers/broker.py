"""Task queue broker (taskiq + Redis; decision 2026-12-07-is-kuyrugu-taskiq).

Run with: `taskiq worker app.workers.entry:broker app.workers.tasks` (the entry
module configures logging; importing this module has no logging side effect,
so the API can enqueue tasks).
Tasks are thin shells over `services/`; delivery is at-least-once, so every
task must be idempotent. Job progress lives in the `jobs` table (ARC-011).
"""

from __future__ import annotations

import logging

from taskiq import TaskiqEvents, TaskiqState
from taskiq_redis import ListQueueBroker

from app.config import get_settings
from app.logging_setup import configure_logging

logger = logging.getLogger(__name__)

# Settings come from the process environment, the same as the API's (OPS-001).
_settings = get_settings()
# The listener blocks on BRPOP with no server-side timeout, so the read timeout must be
# unlimited or every idle period ends in TimeoutError and a worker restart. Dead
# connections are still detected by TCP keepalive and the periodic health check.
broker = ListQueueBroker(
    url=_settings.redis_url(),
    queue_name="justbot:tasks",
    socket_timeout=None,
    socket_connect_timeout=5,
    socket_keepalive=True,
    health_check_interval=30,
)


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def _startup(state: TaskiqState) -> None:
    configure_logging(_settings.log_level)
    logger.info("worker_started env=%s", _settings.justbot_env.value)


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def _shutdown(state: TaskiqState) -> None:
    logger.info("worker_stopped")
