"""The child process: parses one document from stdin and writes one JSON result to stdout.

Started by the supervisor with resource limits already applied (app.runner).
Output: `{"ok": true, "blocks": [...], "meta": {...}}` or `{"ok": false, "code": "..."}`.
Nothing about the document goes to stderr (it is discarded anyway).
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from typing import Any

from app.blocks import check_document
from app.errors import ParseError
from app.page import check_page
from app.parsers import PARSERS, Parser


def run(kind: str, data: bytes, parsers: Mapping[str, Parser]) -> dict[str, Any]:
    parser = parsers.get(kind)
    if parser is None:
        return {"ok": False, "code": "internal"}
    try:
        document = parser(data)
        (check_page if kind == "page" else check_document)(document)
    except ParseError as error:
        return {"ok": False, "code": error.code}
    except MemoryError:
        return {"ok": False, "code": "too_large"}
    except Exception:  # noqa: BLE001 - a parser bug or a hostile document; never shown
        return {"ok": False, "code": "internal"}
    return {"ok": True, **document}


def main(parsers: Mapping[str, Parser] = PARSERS) -> int:
    kind = sys.argv[1] if len(sys.argv) > 1 else ""
    data = sys.stdin.buffer.read()
    result = run(kind, data, parsers)
    try:
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except MemoryError:
        encoded = b'{"ok":false,"code":"too_large"}'
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
