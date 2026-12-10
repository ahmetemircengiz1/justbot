# covers: ING-010, SEC-072
"""Pure parts of the sources feature: the note Markdown subset, download names, the body cap."""

from __future__ import annotations

import pytest

from app.body_limit import BodyLimitMiddleware
from app.errors import ProblemError
from app.services.content.sources import check_note_markdown, download_names


@pytest.mark.parametrize(
    "body",
    [
        "> [a]: javascript:alert(1)\n\n[tıkla][a]",  # a definition inside a block quote
        "- [a]: data:text/html,x\n\n[tıkla][a]",  # inside a list item
        "1. [a]: javascript:x",
        "[a\\]b]: javascript:x",  # an escaped bracket in the label
        "[a\nb]: javascript:x",  # a label over two lines
        "[a]:\n   javascript:x",  # the target on the next line
        "[a]: <javascript:x>",
    ],
)
def test_reference_definitions_in_any_container_are_checked(body: str) -> None:
    with pytest.raises(ProblemError):
        check_note_markdown(body)


@pytest.mark.parametrize(
    "body",
    [
        "[site][a]\n\n[a]: https://ytu.edu.tr",
        "> [a]: mailto:oidb@ytu.edu.tr",
        "[ara](tel:+902123834000) ve [web](https://ytu.edu.tr/a_(b))",
        "Saat 10:00'da; liste [1] ve [2] var.",
    ],
)
def test_allowed_links_pass(body: str) -> None:
    check_note_markdown(body)


@pytest.mark.parametrize(
    ("filename", "content_type", "expected"),
    [
        ("kurallar.markdown", "md", ("kurallar.markdown", "kurallar.markdown")),
        ("sayfa.htm", "html", ("sayfa.htm", "sayfa.htm")),
        ("sayfa.html", "html", ("sayfa.html", "sayfa.html")),
        ("notlar", "txt", ("notlar.txt", "notlar.txt")),
        ("rapor.htm", "txt", ("rapor.htm.txt", "rapor.htm.txt")),
        (None, "note", ("Başlık.md", "Baslik.md")),
    ],
)
def test_download_names_keep_accepted_aliases(filename, content_type, expected) -> None:
    assert download_names(filename, "Başlık", content_type) == expected


async def test_a_body_over_the_cap_after_the_response_started_ends_quietly() -> None:
    """The app answered first, then kept reading: the body ends as if the client left; no error."""
    sent: list[dict] = []
    seen: list[str] = []

    async def app(scope, receive, send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        while True:
            message = await receive()
            seen.append(message["type"])
            if message["type"] == "http.disconnect" or not message.get("more_body"):
                break
        await send({"type": "http.response.body", "body": b"ok"})

    chunks = iter([b"x" * 60, b"x" * 60, b"x" * 60])

    async def receive() -> dict:
        return {"type": "http.request", "body": next(chunks), "more_body": True}

    async def send(message: dict) -> None:
        sent.append(message)

    middleware = BodyLimitMiddleware(app, default_limit=100)
    await middleware({"type": "http", "path": "/x", "headers": []}, receive, send)
    assert seen == ["http.request", "http.disconnect"]
    assert sent[0]["status"] == 200 and sent[-1]["body"] == b"ok"
