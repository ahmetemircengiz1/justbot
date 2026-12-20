"""Job state machine (Spec 02 §12, ARC-011; decision record 2026-12-10-is-durumu-ve-kuyruk).

Each job kind walks a fixed path of states. A job moves only to the next
state of its path; from any unfinished state it may fail, and a running job
may go back to `queued` when it is retried or recovered after a crash (the
stages are idempotent, so a retry starts the path over). `done` and `failed`
are final. Migration 009 enforces the same table in the database.
"""

from __future__ import annotations

from app.models.content import JOB_ERROR_CODES, JOB_KINDS, JOB_STATES

PATHS: dict[str, tuple[str, ...]] = {
    "ingest": ("queued", "sniffing", "parsing", "chunking", "scanning", "embedding", "indexing", "done"),
    "reembed": ("queued", "embedding", "indexing", "done"),
    # Removing a version: its chunks leave the index, its file leaves the object store (#45).
    "delete": ("queued", "indexing", "done"),
    # The publish gate's run (#131): one stage, its result in `gate_runs`.
    "gate": ("queued", "evaluating", "done"),
    # Reading a website target (#153): what changed gets its own ingest jobs.
    "crawl": ("queued", "crawling", "done"),
}
FINAL = frozenset({"done", "failed"})
# A warning, not a failure: the job finishes and its chunks wait for review (ING-090).
WARNING_CODES = frozenset({"injection_flagged"})
FAILURE_CODES = frozenset(JOB_ERROR_CODES) - WARNING_CODES


def _transitions() -> frozenset[tuple[str, str, str]]:
    allowed: set[tuple[str, str, str]] = set()
    for kind, path in PATHS.items():
        for here, there in zip(path, path[1:], strict=False):
            allowed.add((kind, here, there))
        for state in path:
            if state in FINAL:
                continue
            allowed.add((kind, state, "failed"))
            if state != "queued":
                allowed.add((kind, state, "queued"))
    return frozenset(allowed)


TRANSITIONS = _transitions()


def can_move(kind: str, current: str, target: str) -> bool:
    """Whether a job of `kind` may go from `current` to `target` (staying put is not a move)."""
    return (kind, current, target) in TRANSITIONS


def stages(kind: str) -> tuple[str, ...]:
    """The working states of a kind, in order: its path without `queued` and `done`."""
    return PATHS[kind][1:-1]


class JobFailure(Exception):
    """A stage gives up for good with one of the user-facing codes (no internal detail, ING-120)."""

    def __init__(self, code: str) -> None:
        if code not in FAILURE_CODES:
            raise ValueError("unknown job failure code")
        super().__init__(code)
        self.code = code


class LeaseLost(Exception):
    """This worker no longer holds the job (its lease ran out and another worker took it)."""


if set(PATHS) != set(JOB_KINDS) or {s for path in PATHS.values() for s in path} | {"failed"} != set(JOB_STATES):
    raise RuntimeError("job paths are out of step with the jobs table")
