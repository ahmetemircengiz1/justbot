"""Synthetic upload fixtures: minimal Word documents, ZIP bombs and header surgery."""

from __future__ import annotations

import io
import struct
import zipfile

DOCUMENT_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
MACRO_MAIN = "application/vnd.ms-word.document.macroEnabled.main+xml"


def content_types(main: str = DOCUMENT_MAIN) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f'<Override PartName="/word/document.xml" ContentType="{main}"/></Types>'
    ).encode()


def docx(
    extra: dict[str, bytes] | None = None,
    *,
    body: bytes = b"<w:document><w:body><w:p><w:r><w:t>Merhaba</w:t></w:r></w:p></w:body></w:document>",
    main: str = DOCUMENT_MAIN,
    stored: tuple[str, ...] = (),
    comment: bytes = b"",
) -> bytes:
    """A minimal Word document; `extra` parts are added after the required ones."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types(main))
        archive.writestr("word/document.xml", body)
        for name, data in (extra or {}).items():
            archive.writestr(name, data, compress_type=zipfile.ZIP_STORED if name in stored else zipfile.ZIP_DEFLATED)
        archive.comment = comment
    return buffer.getvalue()


def raw_zip(entries: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            archive.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def _central_header(data: bytes, name: str) -> int:
    encoded = name.encode()
    at = data.rfind(b"PK\x05\x06")
    (cd_offset,) = struct.unpack_from("<L", data, at + 16)
    pos = cd_offset
    while data[pos : pos + 4] == b"PK\x01\x02":
        name_length, extra_length, comment_length = struct.unpack_from("<3H", data, pos + 28)
        if data[pos + 46 : pos + 46 + name_length] == encoded:
            return pos
        pos += 46 + name_length + extra_length + comment_length
    raise KeyError(name)


def patch_entry(
    data: bytes,
    name: str,
    *,
    unpacked: int | None = None,
    flags_or: int = 0,
    crc: int | None = None,
    offset: int | None = None,
    local: bool = True,
) -> bytes:
    """Rewrite header fields of one entry (central directory, and the local header unless told not to)."""
    out = bytearray(data)
    central = _central_header(data, name)
    (local_at,) = struct.unpack_from("<L", data, central + 42)
    targets = [(central, 8, 16, 24)]
    if local:
        targets.append((local_at, 6, 14, 22))
    for start, flags_at, crc_at, size_at in targets:
        (flags,) = struct.unpack_from("<H", out, start + flags_at)
        struct.pack_into("<H", out, start + flags_at, flags | flags_or)
        if crc is not None:
            struct.pack_into("<L", out, start + crc_at, crc)
        if unpacked is not None:
            struct.pack_into("<L", out, start + size_at, unpacked)
    if offset is not None:
        struct.pack_into("<L", out, central + 42, offset)
    return bytes(out)


def patch_eocd(data: bytes, *, entries: int) -> bytes:
    out = bytearray(data)
    at = data.rfind(b"PK\x05\x06")
    struct.pack_into("<HH", out, at + 8, entries, entries)
    return bytes(out)


def local_name_byte(data: bytes, name: str, replacement: bytes) -> bytes:
    """Change the first byte of an entry's name in its local header only."""
    out = bytearray(data)
    central = _central_header(data, name)
    (local_at,) = struct.unpack_from("<L", data, central + 42)
    out[local_at + 30 : local_at + 31] = replacement
    return bytes(out)
