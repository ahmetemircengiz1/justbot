"""Synthetic PDFs for the parser tests, built with pikepdf (a test-only dependency).

Text uses the standard Helvetica font with a WinAnsi encoding whose free codes
carry the Turkish letters WinAnsi lacks, so extraction is tested with real
Turkish text. Pages are lists of items: `Text(x, y, text, size)`,
`Grid(x, y, column widths, row height, cells)` for a ruled table, or raw
content-stream bytes.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import dataclass

import pikepdf

_EXTRA = {"ğ": 128, "Ğ": 129, "ş": 130, "Ş": 131, "ı": 132, "İ": 133}
_EXTRA_NAMES = ["gbreve", "Gbreve", "scedilla", "Scedilla", "dotlessi", "Idotaccent"]


@dataclass(frozen=True)
class Text:
    x: float
    y: float
    text: str
    size: float = 11


@dataclass(frozen=True)
class Grid:
    x: float
    y: float  # top edge
    widths: Sequence[float]
    row_height: float
    cells: Sequence[Sequence[str]]


Item = Text | Grid | bytes


def encode(text: str) -> bytes:
    out = bytearray()
    for char in text:
        out += bytes([_EXTRA[char]]) if char in _EXTRA else char.encode("cp1252")
    escaped = bytes(out).replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
    return b"(" + escaped + b")"


def _text(item: Text) -> bytes:
    return b"BT /F1 %.2f Tf %.2f %.2f Td " % (item.size, item.x, item.y) + encode(item.text) + b" Tj ET\n"


def _grid(item: Grid) -> bytes:
    ops = b""
    for row, cells in enumerate(item.cells):
        top = item.y - row * item.row_height
        x = item.x
        for column, width in enumerate(item.widths):
            ops += b"%.2f %.2f %.2f %.2f re S\n" % (x, top - item.row_height, width, item.row_height)
            if column < len(cells) and cells[column]:
                ops += _text(Text(x + 4, top - item.row_height + 6, cells[column], 10))
            x += width
    return ops


def lines(texts: Sequence[str], *, top: float = 750, step: float = 14, x: float = 72, size: float = 11) -> list[Item]:
    return [Text(x, top - n * step, text, size) for n, text in enumerate(texts)]


def make_pdf(
    pages: Sequence[Sequence[Item]],
    *,
    mediabox: Sequence[float] = (0, 0, 612, 792),
    rotate: int = 0,
    user_password: str | None = None,
    owner_password: str | None = None,
    javascript: str | None = None,
    attachment: bytes | None = None,
) -> bytes:
    pdf = pikepdf.new()
    encoding = pikepdf.Dictionary(
        Type=pikepdf.Name.Encoding,
        BaseEncoding=pikepdf.Name.WinAnsiEncoding,
        Differences=pikepdf.Array([128, *(pikepdf.Name("/" + name) for name in _EXTRA_NAMES)]),
    )
    font = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica, Encoding=encoding)
    )
    for items in pages:
        ops = b"".join(item if isinstance(item, bytes) else _text(item) if isinstance(item, Text) else _grid(item) for item in items)
        page = pikepdf.Dictionary(
            Type=pikepdf.Name.Page,
            MediaBox=pikepdf.Array(list(mediabox)),
            Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
            Contents=pdf.make_stream(ops),
        )
        if rotate:
            page.Rotate = rotate
        pdf.pages.append(pikepdf.Page(page))
    if javascript is not None:
        action = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String(javascript)))
        pdf.Root.OpenAction = action
        pdf.Root.Names = pikepdf.Dictionary(JavaScript=pikepdf.Dictionary(Names=pikepdf.Array([pikepdf.String("run"), action])))
    if attachment is not None:
        pdf.attachments["secret.txt"] = pikepdf.AttachedFileSpec(pdf, attachment)
    buffer = io.BytesIO()
    encryption = None
    if user_password is not None or owner_password is not None:
        encryption = pikepdf.Encryption(owner=owner_password or "", user=user_password or "", R=6)
    pdf.save(buffer, encryption=encryption or False)
    return buffer.getvalue()
