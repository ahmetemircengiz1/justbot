# covers: ING-011, ING-054, CON-031
"""Property tests: random bytes never escape the sniffer with anything but SniffRejected (Spec 02 §2
acceptance), chunking never changes a verdict, and the personal-data scanner is total and chunk-blind."""

from __future__ import annotations

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from app.errors import ProblemError
from app.services.content.personal_data import PersonalDataScanner, scan
from app.services.content.sniff import (
    ALLOWED_TYPES,
    ArchiveLimits,
    Sniffer,
    SniffRejected,
    check_extension,
    extension_of,
    inspect_docx,
)
from app.services.content.sources import check_note_markdown, clean_filename, download_names
from tests.upload_fixtures import docx

SMALL = ArchiveLimits(max_entries=20, max_unpacked=50_000, max_ratio=100)
VALID_DOCX = docx({"word/styles.xml": b"<w:styles/>" * 30})


def verdict(data: bytes, step: int, filename: str = "") -> str:
    sniffer = Sniffer(SMALL)
    for start in range(0, len(data), step):
        sniffer.feed(data[start : start + step])
    try:
        kind = sniffer.finish(filename)
        check_extension(filename, kind)
        return kind
    except SniffRejected as rejected:
        return "rejected:" + rejected.code


@given(st.binary(max_size=4096), st.integers(min_value=1, max_value=600), st.text(max_size=40))
@example(b"PK\x03\x04", 1, "")
@example(b"%PDF-1.7", 1, "a.pdf")
@example(b"PK\x05\x06" + bytes(18), 3, "")
def test_random_bytes_get_a_type_or_a_rejection(data: bytes, step: int, filename: str) -> None:
    result = verdict(data, step, filename)
    assert result in ALLOWED_TYPES or result.startswith("rejected:")
    assert verdict(data, max(len(data), 1), filename) == result  # chunk size never matters


@given(st.data())
def test_mutated_word_documents_never_escape(data: st.DataObject) -> None:
    raw = bytearray(VALID_DOCX)
    for _ in range(data.draw(st.integers(min_value=1, max_value=8))):
        at = data.draw(st.integers(min_value=0, max_value=len(raw) - 1))
        raw[at] = data.draw(st.integers(min_value=0, max_value=255))
    mutated = bytes(raw)
    result = verdict(mutated, 997)
    assert result in ALLOWED_TYPES or result.startswith("rejected:")
    try:
        inspect_docx(mutated, SMALL)
    except SniffRejected:
        pass


@given(st.binary(max_size=2048))
def test_inspect_docx_is_total(data: bytes) -> None:
    try:
        inspect_docx(b"PK\x03\x04" + data, SMALL)
    except SniffRejected:
        pass


@given(st.text(max_size=300))
def test_extension_helpers_are_total(name: str) -> None:
    extension = extension_of(name)
    assert extension == "" or (extension.startswith(".") and extension == extension.lower())
    for kind in ALLOWED_TYPES:
        try:
            check_extension(name, kind)
        except SniffRejected as rejected:
            assert rejected.code == "unsupported_type"


@given(st.text(max_size=2000), st.integers(min_value=1, max_value=200))
@example("TR33 0006 1005 1978 6457 8413 26", 7)
@example("kimlik 10000000146 no", 5)
@example("9" * 70 + "10000000146", 70)
def test_personal_data_scan_does_not_depend_on_chunking(text: str, step: int) -> None:
    scanner = PersonalDataScanner()
    for start in range(0, len(text), step):
        scanner.feed(text[start : start + step])
    assert scanner.found == scan(text)
    assert set(scanner.found) <= {"iban", "tckn"}


@given(st.text(max_size=500))
def test_note_markdown_check_is_total(body: str) -> None:
    try:
        check_note_markdown(body)
    except ProblemError as problem:
        assert problem.status == 400


@given(st.text(max_size=300), st.sampled_from(["pdf", "docx", "txt", "md", "html", "note"]))
def test_download_names_are_header_safe(name: str, content_type: str) -> None:
    try:
        display = clean_filename(name)
    except ProblemError:
        display = None
    utf8_name, ascii_name = download_names(display, "Başlık", content_type)
    assert ascii_name.isascii() and '"' not in ascii_name and "\\" not in ascii_name
    assert all(ch.isalnum() or ch in "._-" for ch in ascii_name)
    assert "\r" not in utf8_name and "\n" not in utf8_name


@pytest.mark.parametrize("step", [1, 2, 64])
def test_a_valid_document_survives_any_chunking(step: int) -> None:
    assert verdict(VALID_DOCX, step) == "docx"
