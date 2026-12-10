# covers: ING-011, SEC-070
"""Type from the bytes (ING-011): allowed types, disguised files, and the archive bomb limits."""

from __future__ import annotations

import os

import pytest

from app.services.content.sniff import (
    HEAD_BYTES,
    TAIL_BYTES,
    ArchiveLimits,
    Sniffer,
    SniffRejected,
    check_extension,
    extension_of,
    inspect_docx,
    inspect_zip_directory,
)
from tests.upload_fixtures import (
    DOCUMENT_MAIN,
    MACRO_MAIN,
    docx,
    local_name_byte,
    patch_entry,
    patch_eocd,
    raw_zip,
)

PDF = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"


def sniff(data: bytes, filename: str = "", *, chunk: int | None = None, limits: ArchiveLimits | None = None) -> str:
    sniffer = Sniffer(limits) if limits else Sniffer()
    step = chunk or max(len(data), 1)
    for start in range(0, len(data), step):
        sniffer.feed(data[start : start + step])
    kind = sniffer.finish(filename)
    check_extension(filename, kind)
    return kind


def rejected(data: bytes, filename: str = "", **kwargs) -> str:
    with pytest.raises(SniffRejected) as caught:
        sniff(data, filename, **kwargs)
    return caught.value.code


# --- allowed types ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "filename", "expected"),
    [
        (PDF, "yonetmelik.pdf", "pdf"),
        (b"%PDF-2.0\n...\n%%EOF", "", "pdf"),
        (docx(), "ders.docx", "docx"),
        ("Yaz okulu başvuruları 1 Temmuz'da başlar.\n".encode(), "duyuru.txt", "txt"),
        ("# Başlık\n\n- madde\n".encode(), "", "md"),
        (b"plain words", "notlar.md", "md"),
        ("| a | b |\n|---|---|\n".encode(), "tablo", "md"),
        (b"<!DOCTYPE html><html><body>x</body></html>", "sayfa.html", "html"),
        (b"  <!-- c --><html lang=tr>x", "", "html"),
        (b"<p>Duyuru</p>", "sayfa.htm", "html"),
        (b"<p>Duyuru</p>", "sayfa.txt", "txt"),
        (b"\xef\xbb\xbfMerhaba", "a.txt", "txt"),
        (b"tab\tcr\r\nff\x0c", "", "txt"),
    ],
)
def test_allowed_types_are_named_from_the_bytes(data: bytes, filename: str, expected: str) -> None:
    assert sniff(data, filename) == expected


def test_feeding_in_pieces_changes_nothing() -> None:
    big = docx({"word/media/blob.bin": os.urandom(TAIL_BYTES + 300_000)}, stored=("word/media/blob.bin",))
    assert sniff(big, "b.docx", chunk=7_001) == "docx"
    text = ("çğıöşü İ " * 50_000).encode()
    for step in (1, 3, 4096):
        assert sniff(text[:20_000], chunk=step) == "txt"
    assert sniff(text, chunk=65_536) == "txt"


def test_a_pdf_header_not_at_offset_zero_is_only_text() -> None:
    """Readers find `%PDF` anywhere in the first KiB; here it is text, stored and served as text."""
    assert sniff(b"x%PDF-1.7\n%%EOF") == "txt"
    assert rejected(b"x%PDF-1.7\n%%EOF", "a.pdf") == "unsupported_type"


def test_feed_returns_the_text_only_while_the_upload_is_text() -> None:
    sniffer = Sniffer()
    assert sniffer.feed("\ufeffÇa".encode()) == "Ça"
    assert sniffer.feed(b"\xff") == ""
    assert sniffer.feed(b"more") == ""
    binary = Sniffer()
    assert binary.feed(PDF.replace(b"1 0 obj", b"\x00\x01")) == ""


# --- disguised or unsupported files -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "filename"),
    [
        (b"<!DOCTYPE html><html><script>alert(1)</script></html>", "rapor.pdf"),  # Spec 02 §2 acceptance
        (PDF, "rapor.docx"),
        (docx(), "rapor.pdf"),
        (b"just text", "rapor.pdf"),
        (b"just text", "rapor.exe"),
        (b"just text", "x.tar.gz"),
        (docx(), "makro.docm"),
        (PDF, "rapor.html"),
    ],
)
def test_a_name_claiming_another_family_is_refused(data: bytes, filename: str) -> None:
    assert rejected(data, filename) == "unsupported_type"


@pytest.mark.parametrize(
    "data",
    [
        b"\x7fELF\x02\x01\x01" + bytes(100),
        b"\x89PNG\r\n\x1a\n" + bytes(100),
        b"\xff\xfeM\x00e\x00",  # UTF-16
        "Türkçe".encode("latin-1"),
        b"text with a \x00 byte",
        b"text with an escape \x1b[31m",
        "ok".encode() + "ç".encode()[:1],  # cut inside a character
        b"%PDF-1.8\n%%EOF",
        b"%PDF-1.7\nno end marker",
        b"%PDF-1.7\n%%EOF" + b" " * 2000,  # the marker must be in the last KiB
        raw_zip([("a.txt", b"hello")]),  # a ZIP that is not a Word document
        raw_zip([("[Content_Types].xml", b"x"), ("xl/workbook.xml", b"x")]),
    ],
)
def test_unsupported_bytes_are_refused(data: bytes) -> None:
    assert rejected(data) == "unsupported_type"


@pytest.mark.parametrize("data", [b"", b"   \n\t ", b"\xef\xbb\xbf"])
def test_empty_uploads_are_refused(data: bytes) -> None:
    assert rejected(data) == "empty_document"


@pytest.mark.parametrize(
    ("filename", "expected"),
    [("a.PDF", ".pdf"), ("Rapor v1.2", ""), ("yonetmelik.2024", ""), (".pdf", ""), ("dir/x.md", ".md"), ("x.", ""), ("a.markdown", ".markdown")],
)
def test_extension_of(filename: str, expected: str) -> None:
    assert extension_of(filename) == expected


# --- archive bombs (ING-011 limits) -----------------------------------------------------------------


def test_a_high_ratio_entry_is_a_bomb() -> None:
    assert rejected(docx(body=b"a" * 5_000_000)) == "archive_bomb"


def test_more_than_two_thousand_entries_is_a_bomb() -> None:
    parts = {f"word/media/p{i}.xml": b"<x/>" for i in range(1_998)}
    assert sniff(docx(parts)) == "docx"  # 2,000 entries with the two required parts
    parts["word/media/one-more.xml"] = b"<x/>"
    assert rejected(docx(parts)) == "archive_bomb"


def test_the_unpacked_total_is_capped() -> None:
    data = docx({"word/media/a.bin": os.urandom(5_000)})
    assert sniff(data, limits=ArchiveLimits(max_unpacked=100_000)) == "docx"
    assert rejected(data, limits=ArchiveLimits(max_unpacked=4_000)) == "archive_bomb"


@pytest.mark.parametrize(
    "name", ["word/embeddings/sheet.xlsx", "word/media/inner.zip", "a.7z", "word/x.GZ", "w/inner.docx"]
)
def test_nested_archives_are_bombs(name: str) -> None:
    assert rejected(docx({name: b"PK\x03\x04 tiny"})) == "archive_bomb"


@pytest.mark.parametrize("name", ["word/vbaProject.bin", "word/VBADATA.xml"])
def test_macros_are_refused(name: str) -> None:
    assert rejected(docx({name: b"\xd0\xcf\x11\xe0macro"})) == "unsupported_type"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: patch_entry(d, "word/document.xml", flags_or=0x0001),  # encrypted
        lambda d: patch_entry(d, "word/document.xml", flags_or=0x0040),  # strong encryption
        lambda d: patch_eocd(d, entries=0xFFFF),  # ZIP64 marker
        lambda d: d + b"trailing",  # bytes after the archive
        lambda d: patch_entry(d, "word/document.xml", offset=0, local=False),  # overlapping entries
        lambda d: d[: len(d) // 2] + d[len(d) // 2 + 1 :],  # a byte missing
    ],
)
def test_malformed_or_encrypted_archives_are_refused(mutate) -> None:
    assert rejected(mutate(docx())) == "unsupported_type"


@pytest.mark.parametrize("name", ["../evil.xml", "/abs.xml", "C:/x.xml", "word/./x.xml", "WORD/DOCUMENT.XML"])
def test_unsafe_or_duplicate_entry_names_are_refused(name: str) -> None:
    assert rejected(docx({name: b"<x/>"})) == "unsupported_type"


def test_a_directory_that_stops_short_of_its_end_record_is_refused() -> None:
    data = docx()
    eocd = data.rfind(b"PK\x05\x06")
    # Bytes slipped in between the directory and its end record.
    assert rejected(data[:eocd] + b"\x00" * 46 + data[eocd:]) == "unsupported_type"


def test_a_comment_is_allowed_but_not_data_hidden_after_it() -> None:
    assert sniff(docx(comment=b"made by a tool")) == "docx"
    data = docx(comment=b"made by a tool")
    assert rejected(data[:-3]) == "unsupported_type"


def test_a_directory_larger_than_the_kept_tail_is_a_bomb() -> None:
    names = {f"word/media/{'n' * 600}{i}.xml": b"" for i in range(1_900)}
    data = docx(names)
    assert len(data) > TAIL_BYTES and data.rfind(b"PK\x05\x06") - TAIL_BYTES > 0
    assert rejected(data) == "archive_bomb"


# --- the decompressing check (run before parsing) ------------------------------------------------------


def test_inspect_docx_accepts_a_real_document() -> None:
    inspect_docx(docx({"word/styles.xml": b"<w:styles/>" * 100, "word/media/i.png": b"\x89PNG" + os.urandom(100)}))


def test_a_lying_size_is_a_bomb_when_decompressed() -> None:
    data = docx({"word/media/zeros.bin": bytes(2_000_000)}, body=b"<w:document/>")
    # Declared 100 bytes: passes every declared check, then expands far beyond it.
    lying = patch_entry(data, "word/media/zeros.bin", unpacked=100)
    inspect_zip_directory(lying, len(lying))
    with pytest.raises(SniffRejected) as caught:
        inspect_docx(lying)
    assert caught.value.code == "archive_bomb"


def test_an_archive_hidden_under_an_innocent_name_is_a_bomb() -> None:
    inner = docx()
    with pytest.raises(SniffRejected) as caught:
        inspect_docx(docx({"word/media/image1.png": inner}))
    assert caught.value.code == "archive_bomb"


@pytest.mark.parametrize(
    "data",
    [
        docx(main=MACRO_MAIN),
        docx(main=DOCUMENT_MAIN + '"/><Override PartName="/word/x.xml" ContentType="' + MACRO_MAIN),
        docx(main="application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"),
        patch_entry(docx(), "word/document.xml", crc=0),
        local_name_byte(docx(), "word/document.xml", b"X"),
    ],
)
def test_inspect_docx_refuses_macro_templates_and_inconsistent_headers(data: bytes) -> None:
    inspect_zip_directory(data, len(data))
    with pytest.raises(SniffRejected) as caught:
        inspect_docx(data)
    assert caught.value.code == "unsupported_type"


def test_a_truncated_deflate_stream_is_refused() -> None:
    data = docx(body=os.urandom(3_000))
    corrupt = bytearray(data)
    start = data.find(b"word/document.xml") + len(b"word/document.xml")
    corrupt[start + 10 : start + 20] = b"\xff" * 10
    with pytest.raises(SniffRejected):
        inspect_docx(bytes(corrupt))


def test_rejection_codes_are_closed() -> None:
    with pytest.raises(ValueError):
        SniffRejected("something_else")
    assert HEAD_BYTES < TAIL_BYTES
