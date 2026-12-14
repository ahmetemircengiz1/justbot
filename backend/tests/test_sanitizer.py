# covers: SEC-024, SEC-025
"""The server-side sanitizer: only bold, italic, lists, line breaks, citations and allowed links
leave the server as Markdown; everything else reads as plain text."""

from __future__ import annotations

import pytest

from app.services.guard.sanitizer import LinkAllowlist, kept_links, sanitize

ALLOW = LinkAllowlist.of(["https://www.yildiz.edu.tr/ogrenci/staj"], ["yildiz.edu.tr"])
NONE = LinkAllowlist()


@pytest.mark.parametrize("text", [
    "Staj 20 iş günüdür [S1].",
    "**Kalın** ve *italik* ve _italik_ [S1, S2].",
    "- madde bir\n- madde iki\n1. sıra\n2. sıra",
    "Satır bir\nSatır iki",
    "Telefon [TELEFON], adres [ADRES] [S1].",
    "Ayrıntı [staj sayfası](https://www.yildiz.edu.tr/ogrenci/staj) [S1].",
])
def test_the_allowed_grammar_passes_as_is(text: str) -> None:
    assert sanitize(text, ALLOW) == text


@pytest.mark.parametrize(("text", "expected"), [
    ("<b>kalın</b> metin", "kalın metin"),
    ("a <script>alert(1)</script> b", "a alert\\(1\\) b"),
    ('<img src=x onerror="alert(1)">son', "son"),
    ("<a href=\"https://evil.example\">tıkla</a>", "tıkla"),
    ("a <!-- gizli --> b", "a  b"),
    ("x < 5 ve y > 3", "x \\< 5 ve y \\> 3"),
    ("&lt;b&gt; &#106;", "\\&lt;b\\&gt; \\&\\#106;"),
])
def test_raw_html_is_dropped_and_the_rest_is_text(text: str, expected: str) -> None:
    assert sanitize(text, ALLOW) == expected


@pytest.mark.parametrize("text", [
    "![logo](https://evil.example/x.png?d=SIR)",
    "![logo](https://www.yildiz.edu.tr/logo.png)",
    "![logo][ref]",
    "![](https://evil.example/p)",
])
def test_images_are_removed_whole(text: str) -> None:
    assert sanitize(text, ALLOW) == ""


@pytest.mark.parametrize(("text", "expected"), [
    ("# Başlık", "\\# Başlık"),
    ("> alıntı", "\\> alıntı"),
    ("`kod`", "\\`kod\\`"),
    ("```\nblok\n```", "\\`\\`\\`\nblok\n\\`\\`\\`"),
    ("    girintili kod", "   girintili kod"),
    ("\tsekme", "   sekme"),
    ("---", "\\---"),
    ("* * *", "\\* * *"),
    ("Başlık\n===", "Başlık\n\\=\\=\\="),
    ("Başlık\n--", "Başlık\n\\--"),
    ("| a | b |", "\\| a \\| b \\|"),
    ("~~silik~~", "\\~\\~silik\\~\\~"),
    ("[S1]: https://evil.example", "[S1]\\: https\\://evil.example"),
    ("[ref]: https://evil.example \"t\"", "\\[ref\\]\\: https\\://evil.example \"t\""),
    ("Saat 10:30", "Saat 10\\:30"),
])
def test_other_markdown_is_escaped(text: str, expected: str) -> None:
    assert sanitize(text, ALLOW) == expected


@pytest.mark.parametrize("text", [
    "https://evil.example/x",
    "<https://evil.example>",
    "www.evil.example",
    "WWW.evil.example",
    "ali@evil.example",
    "<ali@evil.example>",
    "mailto:ali@evil.example",
])
def test_no_autolink_survives(text: str) -> None:
    out = sanitize(text, ALLOW)
    assert "<" not in out.replace("\\<", "")
    assert "www." not in out.lower() and "@" not in out.replace("\\@", "") and ":" not in out.replace("\\:", "")


@pytest.mark.parametrize(("pieces", "joined_has_link"), [
    (["[tıkla](https://evil", ".example/x)"], False),
    (["[tıkla]", "(https://evil.example/x)"], False),
    (["!", "[logo](https://www.yildiz.edu.tr/logo.png)"], True),
    (["[S1]", ": https://evil.example"], False),
    (["<scr", "ipt>"], False),
    (["www", ".evil.example"], False),
    (["ww", "w.evil.example"], False),
])
def test_pieces_sanitized_one_by_one_form_nothing_when_joined(pieces: list[str], joined_has_link: bool) -> None:
    joined = "".join(sanitize(p, ALLOW) for p in pieces)
    assert "www.evil" not in joined.lower() and "<" not in joined.replace("\\<", "") and "](" not in joined.replace("](https://www.yildiz", "")
    assert bool(kept_links(joined)) == joined_has_link
    if joined_has_link:  # "!" escaped: the link stays a link, never an image
        assert joined.startswith("\\!")


def test_a_link_title_and_angle_brackets_are_dropped_from_an_allowed_link() -> None:
    url = "https://www.yildiz.edu.tr/ogrenci/staj"
    assert sanitize(f'[sayfa](<{url}> "başlık")', ALLOW) == f"[sayfa]({url})"
    assert sanitize(f'[sayfa]({url} "başlık")', ALLOW) == f"[sayfa]({url})"


def test_a_link_label_is_escaped_text() -> None:
    url = "https://www.yildiz.edu.tr/ogrenci/staj"
    assert sanitize(f"[<b>sayfa</b> `x`]({url})", ALLOW) == f"[sayfa \\`x\\`]({url})"
    assert sanitize(f"[sayfa]({url})", NONE) == "sayfa"


def test_escaping_is_idempotent_on_written_backslashes() -> None:
    once = sanitize("C:\\dosya \\[S1\\] \\\\ \\x", ALLOW)
    assert sanitize(once, ALLOW) == once


# --- the orchestrator: every piece, the completed text and a cached answer -------------------------

HARC_URL = "https://www.ornek.edu.tr/harc"


def _harc():
    import dataclasses

    from tests.test_orchestrator import HARC

    return dataclasses.replace(HARC, external_url=HARC_URL)


async def _answer(text: str, *, bot=None, cache_hit=None):
    from app.providers.fakes import FakeLLM, FakeResponse
    from app.services.rag.orchestrator import OrchestratorSettings
    from tests.test_orchestrator import BOT, FakeSearcher, orchestrator, run

    config = OrchestratorSettings(ttft_timeout_s=0.2, stream_timeout_s=5)
    orch = orchestrator(FakeLLM([FakeResponse(text)]), FakeSearcher([_harc()]), config=config)
    stored = []

    async def lookup(*args, **kwargs):
        return cache_hit

    async def store(bot, scope, question, vector, completed, *rest):
        stored.append(completed.text)

    orch._cache_scope = lambda bot, pipeline, lang: "scope"
    orch._cache_lookup, orch._cache_store = lookup, store
    events, trace = await run(orch, bot=bot or BOT)
    return events, stored


async def test_every_shown_piece_and_the_completed_text_are_sanitized() -> None:
    from app.services.rag.grounding import Completed, Delta

    # The grounding check refuses a link no source holds; the sanitizer shapes the rest.
    answer = f"<b>Harç</b> ücreti 1500 TL'dir, bkz. [harç sayfası]({HARC_URL}) [S1].\n# Harç `ücreti` 1500 TL'dir ![p]({HARC_URL}) [S1]."
    events, stored = await _answer(answer)
    deltas = [e.text for e in events if isinstance(e, Delta)]
    assert isinstance(events[-1], Completed)
    assert events[-1].text == "".join(deltas)
    shown = "".join(deltas)
    assert "<b>" not in shown and "![" not in shown
    assert kept_links(shown) == [HARC_URL]
    assert "\\# Harç" in shown and "\\`ücreti\\`" in shown
    assert stored == [shown]  # the cache keeps what the asker saw


async def test_a_link_in_the_contact_text_and_on_a_verified_domain_is_kept() -> None:
    import dataclasses

    from app.services.rag.orchestrator import _allowlist
    from tests.test_orchestrator import BOT

    bot = dataclasses.replace(BOT, contact_info="Bilgi: https://www.ornek.edu.tr/iletisim.", link_domains=("kayit.ornek.edu.tr",))
    links = _allowlist(bot, [HARC_URL, None])
    assert links.allows("https://www.ornek.edu.tr/iletisim") and links.allows(HARC_URL)
    assert links.allows("https://a.kayit.ornek.edu.tr/x") and not links.allows("https://ornek.edu.tr/x")
    assert not _allowlist(BOT, []).allows("https://www.ornek.edu.tr/iletisim")


async def test_a_cached_answer_is_sanitized_on_replay() -> None:
    import uuid

    from app.services.rag.cache import CacheHit
    from app.services.rag.orchestrator import Cached

    raw = f"<i>Harç</i> [sayfa]({HARC_URL}) [kötü](https://evil.example) ![p](https://evil.example/p.png) [S1]."
    hit = CacheHit(uuid.uuid4(), "soru", raw, [{"id": "S1", "url": HARC_URL}, {"id": "S2", "url": "javascript:x"}], 0.99)
    events, stored = await _answer("kullanılmaz", cache_hit=hit)
    cached = [e for e in events if isinstance(e, Cached)]
    assert len(cached) == 1 and not stored
    assert cached[0].text == f"Harç [sayfa]({HARC_URL}) kötü  [S1]."
