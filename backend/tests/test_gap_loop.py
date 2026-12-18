# covers: RAG-141
"""The worker's clustering loop (#114): a failed pass is logged and the next one still runs; a
cancel stops it."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from app.services.chat.gaps import cluster_loop


class Passes:
    def __init__(self) -> None:
        self.runs = 0

    async def run_once(self) -> int:
        self.runs += 1
        if self.runs == 1:
            raise RuntimeError("the database went away")
        return 0


async def test_a_failed_pass_does_not_stop_the_loop_and_a_cancel_does() -> None:
    passes = Passes()
    task = asyncio.create_task(cluster_loop(passes, every=timedelta(milliseconds=1)))  # type: ignore[arg-type]
    for _ in range(200):
        if passes.runs >= 3:
            break
        await asyncio.sleep(0.005)
    assert passes.runs >= 3
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
