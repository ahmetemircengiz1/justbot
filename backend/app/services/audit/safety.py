"""What audit metadata may hold (ARC-030, SEC-031).

Audit rows are kept for good and leave the system in exports, so metadata
carries only short tokens (role, scope, slug, status), numbers and booleans:
never an address, a name or user text. `record` refuses anything else, and
readers pass rows through `safe_metadata` as a second line.
"""

from __future__ import annotations

import re
from typing import Any

# A metadata value that may leave the system: a short token (role, scope, slug,
# status), a number or a boolean. Anything else (an address, free text) is redacted.
SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.:-]{0,64}")
REDACTED = "[redacted]"


def safe_value(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return True
    if isinstance(value, int | float):
        return True
    return isinstance(value, str) and SAFE_TOKEN.fullmatch(value) is not None


def safe_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Only flat, safe values; nested or unsafe values become a fixed marker."""
    out: dict[str, Any] = {}
    hidden = 0
    for key, value in (metadata or {}).items():
        if SAFE_TOKEN.fullmatch(str(key)):
            name = key
        else:  # numbered, so several hidden keys never overwrite one another
            hidden += 1
            name = f"{REDACTED}#{hidden}"
        out[name] = value if safe_value(value) else REDACTED
    return out


def check_metadata(metadata: dict[str, Any] | None) -> None:
    """Raise if metadata holds anything but flat safe values (a programming error)."""
    for key, value in (metadata or {}).items():
        if SAFE_TOKEN.fullmatch(str(key)) is None or not safe_value(value):
            raise ValueError(f"audit metadata key {key!r} holds a value that may not be logged")
