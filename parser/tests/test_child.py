# covers: ING-012
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app.blocks import MAX_TEXT_CHARS, block, check_document
from app.child import run
from app.errors import ParseError
from app.parsers import PARSERS
from app.parsers.text import parse_plain_text


def test_plain_text_paragraphs():
    document = parse_plain_text("\ufeffBirinci  paragraf\nsatır\r\n\r\n \n İkinci\r\rÜçüncü".encode())
    assert [b["text"] for b in document["blocks"]] == ["Birinci paragraf satır", "İkinci", "Üçüncü"]
    assert all(b["type"] == "paragraph" for b in document["blocks"])
    check_document(document)


def test_long_paragraph_is_split_at_the_block_cap():
    document = parse_plain_text(b"a" * (MAX_TEXT_CHARS * 2 + 1))
    assert [len(b["text"]) for b in document["blocks"]] == [MAX_TEXT_CHARS, MAX_TEXT_CHARS, 1]


@pytest.mark.parametrize("data", [b"", b"   \n\n\t\r\n", b"\xef\xbb\xbf"])
def test_empty_text(data):
    with pytest.raises(ParseError) as error:
        parse_plain_text(data)
    assert error.value.code == "empty_document"


def test_invalid_utf8_is_unsupported():
    with pytest.raises(ParseError) as error:
        parse_plain_text(b"ok \xff")
    assert error.value.code == "unsupported_type"


def test_parse_error_refuses_unknown_codes():
    with pytest.raises(ValueError):
        ParseError("disk full at /var/x")


def test_run_ok():
    result = run("txt", b"merhaba", PARSERS)
    meta = {"pages": None, "ocr_pages": 0, "ocr_low_confidence_pages": 0, "tables": 0, "articles": 0, "warnings": []}
    assert result == {"ok": True, "blocks": [block("paragraph", "merhaba")], "meta": meta}


def test_run_unknown_kind_is_internal():
    assert run("pdf", b"%PDF-1.7", {}) == {"ok": False, "code": "internal"}


def _raises(exc):
    def parser(data):
        raise exc

    return parser


@pytest.mark.parametrize(
    ("parser", "code"),
    [
        (_raises(ParseError("encrypted_pdf")), "encrypted_pdf"),
        (_raises(MemoryError()), "too_large"),
        (_raises(RecursionError()), "internal"),
        (_raises(KeyError("secret detail")), "internal"),
        (lambda data: {"blocks": [{"type": "script"}], "meta": {}}, "internal"),
        (lambda data: "not a document", "internal"),
    ],
)
def test_run_maps_failures(parser, code):
    assert run("txt", b"x", {"txt": parser}) == {"ok": False, "code": code}


def test_more_paragraphs_than_blocks_are_packed(monkeypatch):
    import app.parsers.text as text_parser

    monkeypatch.setattr(text_parser, "MAX_BLOCKS", 3)
    monkeypatch.setattr(text_parser, "MAX_TEXT_CHARS", 10)
    document = parse_plain_text(b"aa\n\nbb\n\ncc\n\ndd\n\nee")
    assert [b["text"] for b in document["blocks"]] == ["aa\n\nbb\n\ncc", "dd\n\nee"]


def test_packing_that_cannot_fit_is_too_large(monkeypatch):
    import app.parsers.text as text_parser

    monkeypatch.setattr(text_parser, "MAX_BLOCKS", 1)
    monkeypatch.setattr(text_parser, "MAX_TEXT_CHARS", 4)
    with pytest.raises(ParseError) as error:
        parse_plain_text(b"aaaa\n\nbbbb")
    assert error.value.code == "too_large"


def test_a_real_word_list_parses():
    words = "\n\n".join(f"kelime{i}" for i in range(150_000)).encode()
    document = parse_plain_text(words)
    check_document(document)
    assert len(document["blocks"]) < 100 and "kelime149999" in document["blocks"][-1]["text"]


@pytest.mark.parametrize(("kind", "data", "absent"), [("txt", b"metin", "trafilatura"), ("md", b"# baslik", "trafilatura"), ("txt", b"metin", "pypdfium2")])
def test_a_child_loads_only_the_parser_its_kind_needs(kind, data, absent):
    """Each document gets a fresh child: importing every parser would cost each job half a second."""
    code = (
        "import sys\nfrom app.parsers import PARSERS\n"
        f"PARSERS[{kind!r}]({data!r})\nprint({absent!r} in sys.modules)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(__file__).parents[1], check=True)
    assert result.stdout.strip() == "False"
