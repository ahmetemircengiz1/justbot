"""File type from the bytes, never from the name or `Content-Type` (ING-011, Spec 04 §9).

Allowed: PDF, DOCX, UTF-8 text (TXT, Markdown, HTML). An upload is fed through
`Sniffer` while it streams to the object store; the sniffer keeps the first
8 KiB, the last 1 MiB and an incremental UTF-8 check, so nothing is buffered
whole. `finish()` names the type or raises `SniffRejected` with a user-facing
code (`unsupported_type`, `archive_bomb`, `empty_document`).

- PDF: `%PDF-1.0`..`%PDF-2.0` at offset 0 and `%%EOF` in the last 1 KiB.
- DOCX: a ZIP read from its central directory (in the kept tail). Limits from
  ING-011: at most 2,000 entries, 100 MB unpacked, 100:1 per entry (so for the
  whole file too: compressed sizes add up to less than the file); no nested archives, no macros (`vbaProject.bin`), no encryption,
  no ZIP64, no overlapping entries, nothing before or after the archive. The
  parts of a Word document (`[Content_Types].xml`, `word/document.xml`) must be
  there. Sizes here are the declared ones; `inspect_docx` decompresses every
  entry under the same caps (output bounded by the declared size, so a lying
  header cannot expand) and runs before parsing, in the worker (#45).
- Text: valid UTF-8 (BOM allowed) without control characters other than tab,
  line feed, carriage return and form feed. HTML when the text starts like an
  HTML document, or when it is named `.html`/`.htm` and holds tags (so hidden
  elements are stripped by the HTML parser, ING-023); Markdown when named so or
  when it has Markdown structure; otherwise plain text.

`check_extension` then refuses a name that claims another family (an HTML file
named `.pdf` is refused, Spec 02 §2 acceptance). The name is never trusted for
the type itself.
"""

from __future__ import annotations

import codecs
import re
import struct
import zlib
from dataclasses import dataclass

ALLOWED_TYPES = ("pdf", "docx", "txt", "md", "html")
REJECT_CODES = frozenset({"unsupported_type", "archive_bomb", "empty_document"})
HEAD_BYTES = 8 * 1024
TAIL_BYTES = 1024 * 1024
PDF_EOF_WINDOW = 1024

# Extension (lower case) -> family the bytes must belong to.
EXTENSIONS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".txt": "text",
    ".md": "text",
    ".markdown": "text",
    ".html": "text",
    ".htm": "text",
}
FAMILY = {"pdf": "pdf", "docx": "docx", "txt": "text", "md": "text", "html": "text"}
_EXTENSION = re.compile(r"\.[a-z][a-z0-9]{0,9}\Z")
_PDF_HEADER = re.compile(rb"\A%PDF-(?:1\.[0-7]|2\.0)")
_FORBIDDEN_CONTROL = re.compile("[\x00-\x08\x0b\x0e-\x1f\x7f]")
_HTML_START = re.compile(
    r"\A(?:\s|<!--.*?-->|<\?xml[^>]{0,200}\?>)*<(?:!doctype\s+html|html|head|body)[\s>/]", re.IGNORECASE | re.DOTALL
)
_TAG = re.compile(r"<[A-Za-z][A-Za-z0-9-]{0,20}[\s/>]")
_MARKDOWN = re.compile(r"^(?:#{1,6}[ \t]+\S|```|~~~|[ \t]{0,3}\|.*\|[ \t]*$)", re.MULTILINE)
_HTML_EXTENSIONS = (".html", ".htm")
_MARKDOWN_EXTENSIONS = (".md", ".markdown")

# ZIP (APPNOTE 6.3): end of central directory, central and local headers.
_EOCD = struct.Struct("<4s4H2LH")
_CENTRAL = struct.Struct("<4s6H3L5H2L")
_LOCAL = struct.Struct("<4s5H3L2H")
_EOCD_SIG, _CENTRAL_SIG, _LOCAL_SIG, _ZIP64_LOCATOR_SIG = b"PK\x05\x06", b"PK\x01\x02", b"PK\x03\x04", b"PK\x06\x07"
_MAX_COMMENT = 0xFFFF
_FLAG_ENCRYPTED, _FLAG_STRONG_ENCRYPTION, _FLAG_UTF8 = 0x0001, 0x0040, 0x0800
_STORED, _DEFLATED = 0, 8
_ARCHIVE_SUFFIXES = frozenset(
    {
        ".zip", ".jar", ".war", ".apk", ".7z", ".rar", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".lz", ".lzma",
        ".tar", ".cab", ".iso", ".docx", ".docm", ".dotx", ".dotm", ".xlsx", ".xlsm", ".xlsb", ".pptx", ".pptm",
        ".odt", ".ods", ".odp",
    }
)
_MACRO_PARTS = frozenset({"vbaproject.bin", "vbadata.xml"})
_REQUIRED_PARTS = ("[content_types].xml", "word/document.xml")
_ARCHIVE_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"7z\xbc\xaf\x27\x1c", b"Rar!", b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00")
_DOCUMENT_MAIN = b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_CONTENT_TYPES_MAX = 1024 * 1024
_INFLATE_STEP = 64 * 1024


class SniffRejected(Exception):
    """The upload is not an allowed type, or breaks an archive limit; `code` is user-facing."""

    def __init__(self, code: str) -> None:
        if code not in REJECT_CODES:
            raise ValueError("unknown sniff rejection code")
        super().__init__(code)
        self.code = code


def _unsupported() -> SniffRejected:
    return SniffRejected("unsupported_type")


def _bomb() -> SniffRejected:
    return SniffRejected("archive_bomb")


@dataclass(frozen=True)
class ArchiveLimits:
    max_entries: int = 2000
    max_unpacked: int = 100 * 1000 * 1000
    max_ratio: int = 100


DEFAULT_LIMITS = ArchiveLimits()


def extension_of(filename: str) -> str:
    """The lower-case extension of a display name (`""` when it has none). Only a dot plus a
    letter and up to nine letters or digits counts, so `Rapor v1.2` has none."""
    base = filename.replace("\\", "/").rsplit("/", 1)[-1].lower()
    match = _EXTENSION.search(base)
    return match.group(0) if match and match.start() > 0 else ""


def check_extension(filename: str, content_type: str) -> None:
    """A name with an extension must name the family the bytes belong to; an unknown one is refused."""
    extension = extension_of(filename)
    if not extension:
        return
    family = EXTENSIONS.get(extension)
    if family is None or family != FAMILY[content_type]:
        raise _unsupported()


class Sniffer:
    """Fed the upload chunk by chunk; `finish()` decides. Keeps O(1 MiB) whatever the size."""

    def __init__(self, limits: ArchiveLimits = DEFAULT_LIMITS) -> None:
        self._limits = limits
        self._head = bytearray()
        self._tail = bytearray()
        self.size = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")("strict")
        self._text = True
        self._started = False
        self._has_content = False

    def feed(self, chunk: bytes) -> str:
        """Take the next chunk. Returns its text while the upload is still valid UTF-8 text
        (for the personal-data check), otherwise `""`."""
        if not chunk:
            return ""
        if len(self._head) < HEAD_BYTES:
            self._head += chunk[: HEAD_BYTES - len(self._head)]
        if len(chunk) >= TAIL_BYTES:
            self._tail = bytearray(chunk[-TAIL_BYTES:])
        else:
            self._tail += chunk
            if len(self._tail) > TAIL_BYTES:
                del self._tail[: len(self._tail) - TAIL_BYTES]
        self.size += len(chunk)
        if not self._text:
            return ""
        try:
            text = self._decoder.decode(chunk)
        except UnicodeDecodeError:
            self._text = False
            return ""
        if not self._started and text:
            self._started = True
            text = text.removeprefix("\ufeff")
        if _FORBIDDEN_CONTROL.search(text):
            self._text = False
            return ""
        if not self._has_content and text.strip():
            self._has_content = True
        return text

    def finish(self, filename: str = "") -> str:
        """The content type (`pdf`, `docx`, `txt`, `md`, `html`) or SniffRejected."""
        if self.size == 0:
            raise SniffRejected("empty_document")
        head = bytes(self._head)
        if head.startswith(b"%PDF-"):
            if _PDF_HEADER.match(head) is None or b"%%EOF" not in bytes(self._tail[-PDF_EOF_WINDOW:]):
                raise _unsupported()
            return "pdf"
        if head.startswith(_LOCAL_SIG):
            inspect_zip_directory(bytes(self._tail), self.size, self._limits)
            return "docx"
        if not self._text:
            raise _unsupported()
        try:
            self._decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            raise _unsupported() from None
        if not self._has_content:
            raise SniffRejected("empty_document")
        return _text_kind(head.decode("utf-8", errors="ignore").removeprefix("\ufeff"), extension_of(filename))


def _text_kind(start: str, extension: str) -> str:
    if _HTML_START.match(start) or (extension in _HTML_EXTENSIONS and _TAG.search(start)):
        return "html"
    if extension in _MARKDOWN_EXTENSIONS or _MARKDOWN.search(start):
        return "md"
    return "txt"


# --- ZIP / DOCX -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class ZipEntry:
    name: str
    raw_name: bytes
    offset: int
    compressed: int
    unpacked: int
    method: int
    flags: int
    crc: int


def _find_eocd(tail: bytes) -> int:
    """The end-of-central-directory record whose comment runs exactly to the end of the file."""
    floor = max(0, len(tail) - (_EOCD.size + _MAX_COMMENT))
    pos = tail.rfind(_EOCD_SIG, floor)
    while pos != -1:
        if pos + _EOCD.size <= len(tail):
            (comment_length,) = struct.unpack_from("<H", tail, pos + 20)
            if pos + _EOCD.size + comment_length == len(tail):
                return pos
        pos = tail.rfind(_EOCD_SIG, floor, pos)
    raise _unsupported()


def _entry_name(raw: bytes, flags: int) -> str:
    try:
        name = raw.decode("utf-8") if flags & _FLAG_UTF8 else raw.decode("cp437")
    except UnicodeDecodeError:
        raise _unsupported() from None
    parts = name.split("/")
    if (
        not name
        or name.startswith("/")
        or "\\" in name
        or "\x00" in name
        or ":" in parts[0]
        or any(p in (".", "..") for p in parts)
    ):
        raise _unsupported()
    return name


def inspect_zip_directory(tail: bytes, total_size: int, limits: ArchiveLimits = DEFAULT_LIMITS) -> list[ZipEntry]:
    """Check a DOCX from its central directory; `tail` is the last bytes of the file (all of it
    when small). Declared sizes only; see `inspect_docx` for the decompressing check."""
    if len(tail) > total_size or total_size < _EOCD.size:
        raise _unsupported()
    pos = _find_eocd(tail)
    _, disk, cd_disk, disk_entries, entries, cd_size, cd_offset, _ = _EOCD.unpack_from(tail, pos)
    if pos >= 20 and tail[pos - 20 : pos - 16] == _ZIP64_LOCATOR_SIG:
        raise _unsupported()
    if 0xFFFF in (disk, cd_disk, disk_entries, entries) or 0xFFFFFFFF in (cd_size, cd_offset):
        raise _unsupported()
    if disk != 0 or cd_disk != 0 or disk_entries != entries:
        raise _unsupported()
    if entries > limits.max_entries:
        raise _bomb()
    base = total_size - len(tail)
    start = cd_offset - base
    if start < 0:
        raise _bomb()  # a directory larger than the kept tail: far beyond any Word document
    found: list[ZipEntry] = []
    seen: set[str] = set()
    unpacked_total = 0
    at = start
    for _ in range(entries):
        if at + _CENTRAL.size > pos:
            raise _unsupported()
        (
            signature, _made, _need, flags, method, _time, _date, crc, compressed, unpacked,
            name_length, extra_length, comment_length, disk_start, _internal, _external, offset,
        ) = _CENTRAL.unpack_from(tail, at)
        if signature != _CENTRAL_SIG:
            raise _unsupported()
        if 0xFFFFFFFF in (compressed, unpacked, offset) or disk_start != 0:
            raise _unsupported()
        if flags & (_FLAG_ENCRYPTED | _FLAG_STRONG_ENCRYPTION) or method not in (_STORED, _DEFLATED):
            raise _unsupported()
        if method == _STORED and compressed != unpacked:
            raise _unsupported()
        name_start = at + _CENTRAL.size
        at = name_start + name_length + extra_length + comment_length
        if at > pos:
            raise _unsupported()
        raw_name = tail[name_start : name_start + name_length]
        name = _entry_name(raw_name, flags)
        key = name.lower()
        if key in seen:
            raise _unsupported()
        seen.add(key)
        if unpacked and (compressed == 0 or unpacked > limits.max_ratio * compressed):
            raise _bomb()
        unpacked_total += unpacked
        if unpacked_total > limits.max_unpacked:
            raise _bomb()
        base_name = key.rsplit("/", 1)[-1]
        if base_name in _MACRO_PARTS:
            raise _unsupported()
        if any(key.endswith(suffix) for suffix in _ARCHIVE_SUFFIXES):
            raise _bomb()
        found.append(ZipEntry(name, raw_name, offset, compressed, unpacked, method, flags, crc))
    if at != pos:
        raise _unsupported()  # the directory does not end where its end record begins
    if any(part not in seen for part in _REQUIRED_PARTS):
        raise _unsupported()
    # Entries in order, each local header plus data ending before the next: overlapping
    # entries (one compressed stream counted many times) are a known bomb shape.
    ordered = sorted(found, key=lambda e: e.offset)
    if not ordered or ordered[0].offset != 0:
        raise _unsupported()
    for entry, following in zip(ordered, [*ordered[1:], None], strict=True):
        end = entry.offset + _LOCAL.size + len(entry.raw_name) + entry.compressed
        if end > (following.offset if following is not None else cd_offset):
            raise _unsupported()
    return found


def inspect_docx(data: bytes, limits: ArchiveLimits = DEFAULT_LIMITS) -> None:
    """The whole-file DOCX check, before parsing: the directory check, then every entry read
    from its local header and decompressed under its declared size (a stream that would grow
    past it is a bomb), CRC-checked, scanned for archive magic, and `[Content_Types].xml` read
    for a macro-enabled or non-document main part."""
    entries = inspect_zip_directory(data, len(data), limits)
    content_types = b""
    for entry in entries:
        if entry.offset + _LOCAL.size > len(data):
            raise _unsupported()
        (
            signature, _need, flags, method, _time, _date, _crc, _compressed, _unpacked, name_length, extra_length,
        ) = _LOCAL.unpack_from(data, entry.offset)
        name_start = entry.offset + _LOCAL.size
        if (
            signature != _LOCAL_SIG
            or method != entry.method
            or (flags & ~0x0008) != (entry.flags & ~0x0008)
            or data[name_start : name_start + name_length] != entry.raw_name
        ):
            raise _unsupported()  # the local header disagrees with the directory
        data_start = name_start + name_length + extra_length
        payload = data[data_start : data_start + entry.compressed]
        if len(payload) != entry.compressed:
            raise _unsupported()
        content = _inflate(payload, entry, limits)
        if any(content.startswith(magic) for magic in _ARCHIVE_MAGIC):
            raise _bomb()
        if entry.name.lower() == "[content_types].xml":
            content_types = content
    lowered = content_types.lower()
    if b"macroenabled" in lowered or _DOCUMENT_MAIN not in lowered:
        raise _unsupported()


def _inflate(payload: bytes, entry: ZipEntry, limits: ArchiveLimits) -> bytes:
    """Up to the first 1 MiB of an entry's content (enough for the checks); the rest is
    decompressed and counted but not kept."""
    if entry.method == _STORED:
        output_size, crc, kept = len(payload), zlib.crc32(payload), payload[:_CONTENT_TYPES_MAX]
    else:
        inflater = zlib.decompressobj(-zlib.MAX_WBITS)
        output_size, crc, kept_parts, kept_size = 0, 0, [], 0
        pending = payload
        while True:
            try:
                piece = inflater.decompress(pending, _INFLATE_STEP)
            except zlib.error:
                raise _unsupported() from None
            pending = inflater.unconsumed_tail
            output_size += len(piece)
            if output_size > entry.unpacked or output_size > limits.max_unpacked:
                raise _bomb()
            crc = zlib.crc32(piece, crc)
            if kept_size < _CONTENT_TYPES_MAX and piece:
                kept_parts.append(piece[: _CONTENT_TYPES_MAX - kept_size])
                kept_size += len(kept_parts[-1])
            if inflater.eof or (not piece and not pending):
                break
        if not inflater.eof or inflater.unused_data:
            raise _unsupported()
        kept = b"".join(kept_parts)
    if output_size != entry.unpacked or crc != entry.crc:
        raise _unsupported()
    return kept
