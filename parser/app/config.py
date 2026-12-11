"""Sandbox settings from the environment, bounded (ING-012 defaults: 120 s, 1 GiB)."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _int(name: str, default: int, low: int, high: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    value = int(raw)
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return value


@dataclass(frozen=True)
class Limits:
    timeout_seconds: int = 120
    memory_bytes: int = 1024**3
    max_input_bytes: int = 25 * 1024 * 1024
    max_output_bytes: int = 64 * 1024 * 1024
    max_file_bytes: int = 64 * 1024 * 1024  # anything a parser writes to its temporary directory
    max_open_files: int = 64
    max_processes: int = 32  # processes and threads of the sandbox user, fork bombs stop here


@dataclass(frozen=True)
class Settings:
    port: int
    read_timeout_seconds: int
    work_root: str
    reap_strays: bool
    limits: Limits


def from_environment() -> Settings:
    limits = Limits(
        timeout_seconds=_int("PARSER_TIMEOUT_SECONDS", 120, 1, 3600),
        memory_bytes=_int("PARSER_MEMORY_BYTES", 1024**3, 64 * 1024 * 1024, 16 * 1024**3),
        max_input_bytes=_int("PARSER_MAX_INPUT_BYTES", 25 * 1024 * 1024, 1024, 1024**3),
        max_output_bytes=_int("PARSER_MAX_OUTPUT_BYTES", 64 * 1024 * 1024, 1024, 1024**3),
    )
    return Settings(
        port=_int("PARSER_PORT", 8700, 1, 65535),
        read_timeout_seconds=_int("PARSER_READ_TIMEOUT_SECONDS", 60, 1, 3600),
        work_root=os.environ.get("PARSER_WORK_ROOT", "/tmp"),
        # Only inside the sandbox container: kills every other process of the container.
        reap_strays=os.environ.get("PARSER_REAP_STRAYS") == "1",
        limits=limits,
    )
