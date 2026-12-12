"""Building a document from structured content (DOCX, HTML, Markdown, text).

`Builder` collects blocks in reading order, splits text longer than a block may
be, enforces the document caps (`too_large`) and finishes with the quality
report. `markdown_table` turns table rows into the Markdown table every parser
emits for a table block.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from app import quality
from app.blocks import MAX_BLOCKS, MAX_LEVEL, MAX_TEXT_CHARS, MAX_TOTAL_CHARS, block
from app.errors import ParseError

_SPACES = re.compile(r"\s+")
MAX_TABLE_COLUMNS = 64  # a wider "table" is a layout grid or an attack, not a regulation table
MAX_ROW_PADDING = 256  # empty cells a row gets for spans; past it spans stop padding (text is kept)


def decode(data: bytes | bytearray) -> str:
    """UTF-8 text without its byte order mark; anything else is not a text document."""
    try:
        return bytes(data).decode("utf-8").removeprefix("\ufeff")
    except UnicodeDecodeError:
        raise ParseError("unsupported_type") from None


def squeeze(text: str) -> str:
    """Runs of whitespace (line breaks included) as one space, trimmed."""
    return _SPACES.sub(" ", text).strip()


def pad_span(row: list[str], span: int) -> None:
    """The empty cells after a cell spanning `span` columns, while the row is narrow enough:
    a page of colspan=64 cells must not grow into millions of empty strings."""
    row.extend([""] * min(span - 1, max(0, MAX_ROW_PADDING - len(row))))


def markdown_table(rows: Sequence[Sequence[str]]) -> tuple[str, int, int] | None:
    """(markdown, rows, columns) of a table, or None when it has no two used columns: a one-column
    box is running text, not a table. Empty rows and empty columns are dropped; the text of used
    columns past MAX_TABLE_COLUMNS is joined into the last one, never lost. `|` in a cell is
    escaped so it cannot open a new cell."""
    cleaned = [[squeeze(cell) for cell in row] for row in rows]
    cleaned = [row for row in cleaned if any(row)]
    if not cleaned:
        return None
    width = max(len(row) for row in cleaned)
    padded = [row + [""] * (width - len(row)) for row in cleaned]
    used = [column for column in range(width) if any(row[column] for row in padded)]
    if len(used) < 2:
        return None
    if len(used) > MAX_TABLE_COLUMNS:
        kept, rest = used[: MAX_TABLE_COLUMNS - 1], used[MAX_TABLE_COLUMNS - 1 :]
        narrowed = [[row[column] for column in kept] + [" ".join(row[c] for c in rest if row[c])] for row in padded]
        used = kept + rest[:1]
    else:
        narrowed = [[row[column] for column in used] for row in padded]
    table = [[cell.replace("\\", "\\\\").replace("|", "\\|") for cell in row] for row in narrowed]
    lines = ["| " + " | ".join(table[0]) + " |", "|" + " --- |" * len(used)]
    lines.extend("| " + " | ".join(row) + " |" for row in table[1:])
    return "\n".join(lines), len(table), len(used)


class Builder:
    def __init__(self, *, limit_blocks: bool = True) -> None:
        """`limit_blocks=False` lets a caller collect more than MAX_BLOCKS blocks and pack them
        itself; the character cap still holds."""
        self.limit_blocks = limit_blocks
        self.blocks: list[dict[str, Any]] = []
        self.tables = 0
        self.warnings: set[str] = set()
        self._chars = 0

    def add(self, kind: str, text: str, *, level: int | None = None, attrs: dict[str, Any] | None = None) -> None:
        text = text.strip()
        if not text:
            return
        if level is not None:
            level = max(1, min(level, MAX_LEVEL))
        for start in range(0, len(text), MAX_TEXT_CHARS):
            self.blocks.append(block(kind, text[start : start + MAX_TEXT_CHARS], level=level, attrs=attrs))
        self._chars += len(text)
        if (self.limit_blocks and len(self.blocks) > MAX_BLOCKS) or self._chars > MAX_TOTAL_CHARS:
            raise ParseError("too_large")

    def table(self, rows: Sequence[Sequence[str]]) -> bool:
        """Add a table block; False (nothing added) when the rows are not a table."""
        found = markdown_table(rows)
        if found is None:
            return False
        markdown, row_count, column_count = found
        self.add("table", markdown, attrs={"rows": row_count, "cols": column_count})
        self.tables += 1
        return True

    def finish(self, *, judge_structure: bool = True) -> dict[str, Any]:
        if not self.blocks:
            raise ParseError("empty_document")
        meta = quality.summarize(
            self.blocks, self.warnings, pages=None, tables=self.tables, judge_structure=judge_structure
        )
        return {"blocks": self.blocks, "meta": meta}
