"""Build the breached-password digest file used by the password policy (SEC-042).

Input: a newline-separated password list (default source: NCSC "100k most used
passwords", via SecLists, MIT; original data UK NCSC, Open Government Licence
v3.0). Output: sorted, de-duplicated 16-byte prefixes of SHA-256 over the
normalized password (NFKC + casefold), so the repository never holds a
plain-text password list. The normalization must equal
`app.services.auth.passwords.normalize_for_breach_check` (locked by a test).

Usage: python -I scripts/build_breached_list.py <list.txt> <out.bin>
"""

from __future__ import annotations

import hashlib
import sys
import unicodedata
from pathlib import Path

DIGEST_BYTES = 16


def digest(password: str) -> bytes:
    normalized = unicodedata.normalize("NFKC", password).casefold()
    return hashlib.sha256(normalized.encode("utf-8")).digest()[:DIGEST_BYTES]


def main(src: Path, out: Path) -> int:
    digests: set[bytes] = set()
    with src.open("r", encoding="utf-8-sig", errors="strict", newline="") as fh:  # BOM-safe
        for line in fh:
            password = line.rstrip("\r\n")
            if password:
                digests.add(digest(password))
    out.write_bytes(b"".join(sorted(digests)))
    print(f"breached_list_built entries={len(digests)} bytes={out.stat().st_size}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(Path(sys.argv[1]), Path(sys.argv[2])))
