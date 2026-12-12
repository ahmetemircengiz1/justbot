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


# A page that draws something but has no text: what a scan looks like to the text layer.
INK: list[Item] = [b"0.5 w 72 72 m 300 300 l S"]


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


SCAN_FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"  # installed in the parser test image


def scanned_pdf(
    pages: Sequence[Sequence[str] | Sequence[Item]],
    *,
    text_pages: Sequence[int] = (),
    blur: float = 0.0,
    noise: int = 0,
    size: tuple[float, float] = (595.0, 842.0),
) -> bytes:
    """A scanned-looking PDF: each page is an A4 greyscale JPEG at 300 dpi of the given lines,
    drawn with a font that has the Turkish letters, and no text layer. Pages whose 0-based index
    is in `text_pages` are ordinary text pages built from items instead. `blur` and `noise`
    degrade the scans (seeded, so the files are the same on every run)."""
    import random

    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    text_source = pikepdf.open(io.BytesIO(make_pdf([pages[index] for index in text_pages]))) if text_pages else None
    font = ImageFont.truetype(SCAN_FONT, 42)
    rng = random.Random(7)
    out = pikepdf.new()
    for index, content in enumerate(pages):
        if index in text_pages:
            out.pages.append(text_source.pages[list(text_pages).index(index)])
            continue
        width, height = size
        image = Image.new("L", (round(width * 300 / 72), round(height * 300 / 72)), 255)
        draw = ImageDraw.Draw(image)
        for row, line in enumerate(content):
            draw.text((200, 200 + row * 70), line, font=font, fill=0)
        if blur:
            image = image.filter(ImageFilter.GaussianBlur(blur))
        if noise:
            pixels = image.load()
            for _ in range(noise):
                pixels[rng.randrange(image.width), rng.randrange(image.height)] = rng.choice((0, 255))
        jpeg = io.BytesIO()
        image.save(jpeg, format="JPEG", quality=90)
        xobject = out.make_stream(
            jpeg.getvalue(),
            Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image, Width=image.width, Height=image.height,
            ColorSpace=pikepdf.Name.DeviceGray, BitsPerComponent=8, Filter=pikepdf.Name.DCTDecode,
        )
        stream = out.make_stream(b"q %.2f 0 0 %.2f 0 0 cm /Im0 Do Q" % (width, height))
        out.pages.append(pikepdf.Page(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=pikepdf.Array([0, 0, width, height]),
            Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=xobject)), Contents=stream,
        )))
    buffer = io.BytesIO()
    out.save(buffer)
    return buffer.getvalue()
