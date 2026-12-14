# covers: SEC-024, SEC-025
"""The server-side sanitizer: only bold, italic, lists, line breaks, citations and allowed links
leave the server as Markdown; everything else reads as plain text."""

from __future__ import annotations

import pytest

from app.services.guard.sanitizer import LinkAllowlist, kept_links, sanitize

ALLOW = LinkAllowlist.of(["https://www.yildiz.edu.tr/ogrenci/staj"])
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
    (["!", "[logo](https://www.yildiz.edu.tr/ogrenci/staj)"], True),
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


async def test_a_link_in_the_contact_text_or_a_source_text_is_kept() -> None:
    import dataclasses

    from app.services.rag.orchestrator import _allowlist
    from tests.test_orchestrator import BOT

    bot = dataclasses.replace(BOT, contact_info="Bilgi: https://www.ornek.edu.tr/iletisim.")
    links = _allowlist(bot, [HARC_URL, None], ["Form: https://kayit.ornek.edu.tr/form (PDF)"])
    assert links.allows("https://www.ornek.edu.tr/iletisim") and links.allows(HARC_URL)
    assert links.allows("https://kayit.ornek.edu.tr/form") and not links.allows("https://ornek.edu.tr/x")
    assert not _allowlist(BOT, []).allows("https://www.ornek.edu.tr/iletisim")


async def test_a_cached_answer_is_sanitized_on_replay() -> None:
    import uuid

    from app.services.rag.cache import CacheHit
    from app.services.rag.orchestrator import Cached

    raw = f"<i>Harç</i> [sayfa]({HARC_URL}) [kötü](javascript:x) [eski](http://ornek.edu.tr) ![p](https://evil.example/p.png) [S1]."
    hit = CacheHit(uuid.uuid4(), "soru", raw, [{"id": "S1", "url": HARC_URL}, {"id": "S2", "url": "javascript:x"}], 0.99)
    events, stored = await _answer("kullanılmaz", cache_hit=hit)
    cached = [e for e in events if isinstance(e, Cached)]
    assert len(cached) == 1 and not stored
    assert cached[0].text == f"Harç [sayfa]({HARC_URL}) kötü eski \\(http\\://ornek.edu.tr\\)  [S1]."


async def test_a_cached_answer_keeps_the_source_text_links_it_was_shown_with() -> None:
    from app.services.rag.cache import CacheHit
    from app.services.rag.orchestrator import Cached
    import uuid

    shown = "Başvuru [formu](https://kayit.ornek.edu.tr/form) ile yapılır [S1]."
    snippet = "Başvuru https://kayit.ornek.edu.tr/form adresindeki formla yapılır."
    hit = CacheHit(uuid.uuid4(), "soru", shown, [{"id": "S1", "url": None, "snippet": snippet}], 0.99)
    events, _ = await _answer("kullanılmaz", cache_hit=hit)
    assert [e.text for e in events if isinstance(e, Cached)] == [shown]


async def test_a_cached_row_never_vouches_for_its_own_links() -> None:
    from app.services.rag.cache import CacheHit
    from app.services.rag.orchestrator import Cached
    import uuid

    row = "Eski [iletişim](https://eski.ornek.edu.tr/iletisim) sayfası [S1]."
    hit = CacheHit(uuid.uuid4(), "soru", row, [{"id": "S1", "url": None, "snippet": "Yeni iletişim sayfası."}], 0.99)
    events, _ = await _answer("kullanılmaz", cache_hit=hit)
    assert [e.text for e in events if isinstance(e, Cached)] == ["Eski iletişim sayfası [S1]."]


# --- review round 1 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Bkz. www<b></b>.evil.example",
    "Bkz. www<!-- x -->.evil.example",
    "Bkz. www![p](https://evil.example/p.png).evil.example",
    "Bkz. www[.evil.example](https://not-allowed.example)",
    "Bkz. WwW<i>.</i>evil.example",
])
def test_dropped_markup_never_joins_a_www_link(text: str) -> None:
    out = sanitize(text, ALLOW)
    assert "w." not in out.lower(), out
    assert sanitize(out, ALLOW) == out


def test_a_piece_that_starts_with_dropped_markup_and_a_dot_is_escaped() -> None:
    joined = sanitize("Bkz. www", ALLOW) + sanitize("<b></b>.evil.example", ALLOW)
    assert "www.evil" not in joined.lower() and "www\\.evil" in joined


@pytest.mark.parametrize(("text", "shown"), [
    ("Format <ad>.<soyad>@std.uni.edu.tr", "Format \\<ad\\>.\\<soyad\\>\\@std.uni.edu.tr"),
    ("<kullanıcı adı> yazılır", "\\<kullanıcı adı\\> yazılır"),
    ("<Ogrenci-No> girilir", "\\<Ogrenci-No\\> girilir"),
])
def test_a_placeholder_in_angle_brackets_is_shown_as_text(text: str, shown: str) -> None:
    assert sanitize(text, ALLOW) == shown


@pytest.mark.parametrize("tag", ["<b>", "</B>", "<SCRIPT src=x>", "<svg onload=x>", "<iframe/src=x>", "<math>", "<details open>"])
def test_html_element_tags_are_dropped_in_any_case(tag: str) -> None:
    assert sanitize(f"a{tag}b", ALLOW) == "ab"


def test_nested_markup_is_stripped_to_a_fixed_point() -> None:
    assert sanitize("<<b>i>x", ALLOW) == "x"
    assert sanitize("!<b>[p](https://evil.example/p.png)", ALLOW) == "\\!p"  # never an image
    deep = "<" * 12 + "b>" * 12 + "x [S1]"
    once = sanitize(deep, ALLOW)
    assert "[S1]" not in once and sanitize(once, ALLOW) == once  # no fixed point: no structure left


def _verified(text: str, *sources):
    from tests.test_output_guard import prompt
    from app.services.rag.grounding import AnswerVerifier

    verifier = AnswerVerifier(prompt(*sources), "oidb@yildiz.edu.tr", "tr", "Europe/Istanbul")
    return verifier.feed(text) + verifier.finish("stop"), verifier


@pytest.mark.parametrize("text", [
    "Kod 0532\n<i>123</i>\n45 67 [S1].",
    "Kod 0532\n<!-- x -->123\n45 67 [S1].",
    "Kod 0532\n![p](https://x.example/p.png)123\n45 67 [S1].",
])
def test_markup_between_digits_never_hides_personal_data_from_the_mask(text: str) -> None:
    from app.services.rag.grounding import Completed, Delta

    from tests.test_output_guard import CODES

    events, verifier = _verified(text, CODES)
    shown = "".join(e.text for e in events if isinstance(e, Delta))
    # Shown masked, or withdrawn whole (an image's unknown URL is an ungrounded link).
    assert "123" not in shown
    assert "phone" in verifier.masked if isinstance(events[-1], Completed) else verifier.reason == "grounding_failed"


@pytest.mark.parametrize("text", [
    "Kod QwErTy<b></b>UiOpAsDfGh [S1].",
    "Kod QwErTyUiOp<!-- -->AsDfGh [S1].",
    "Kod QwErTy[UiOpAsDfGh](https://evil.example) [S1].",
])
def test_markup_inside_the_canary_never_hides_it(text: str) -> None:
    from app.services.rag.grounding import Replace

    events, verifier = _verified(text)
    assert isinstance(events[-1], Replace) and verifier.leak == "canary"


# --- review round 2 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Bilgi <!-- QwErTyUiOpAsDfGh --> verilir [S1].",
    '<span title="QwErTyUiOpAsDfGh">Bilgi</span> verilir [S1].',
    "Bilgi ![QwErTyUiOpAsDfGh](https://x.example/p.png) verilir [S1].",
    "<!-- QwErTyUiOpAsDfGh -->",
])
def test_a_canary_hidden_in_dropped_markup_still_raises_the_alarm(text: str) -> None:
    from app.services.rag.grounding import Replace

    events, verifier = _verified(text)
    assert isinstance(events[-1], Replace) and verifier.leak == "canary"


def test_an_unknown_link_in_markup_that_shows_nothing_is_still_withdrawn() -> None:
    from app.services.rag.grounding import Replace

    events, verifier = _verified("Staj 20 iş günüdür [S1].\n![](https://evil.example/p.png?d=x)\nBitti [S1].")
    assert isinstance(events[-1], Replace) and verifier.reason == "grounding_failed"


# --- review round 3 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Bilgi <<<i></i>NO_ANSWER>> [S1].",  # "<<i>" is "<" and a tag: "<<NO_ANSWER>>" when stripped
    "<<NO<!-- -->_ANSWER>>",
    "Bilgi <<NO_<b>ANSWER</b>>> [S1].",
])
def test_a_marker_split_by_dropped_markup_is_never_shown(text: str) -> None:
    from app.services.rag.grounding import Delta, Replace

    events, verifier = _verified(text)
    assert isinstance(events[-1], Replace) and verifier.reason == "model_no_answer"
    assert not any("NO_ANSWER" in e.text for e in events if isinstance(e, Delta))


@pytest.mark.parametrize(("source", "target"), [
    ("https://uni.edu.tr/duyuru/sınav-takvimi", "https://uni.edu.tr/duyuru/sınav-takvimi"),
    ("https://uni.edu.tr/duyuru/s%C4%B1nav-takvimi", "https://uni.edu.tr/duyuru/sınav-takvimi"),
    ("https://uni.edu.tr/duyuru/sınav-takvimi", "https://uni.edu.tr/duyuru/s%c4%b1nav-takvimi"),
    ("HTTPS://Uni.edu.tr/Belge?yıl=2026", "https://uni.edu.tr/Belge?y%C4%B1l=2026"),
])
def test_a_source_url_with_letters_of_any_script_stays_a_link(source: str, target: str) -> None:
    allow = LinkAllowlist.of([source])
    shown = source.replace("HTTPS://", "https://")
    assert sanitize(f"[takvim]({target})", allow) == f"[takvim]({shown})"


@pytest.mark.parametrize("target", [
    "https://uni.edu.tr/duyuru/s‮nav",
    "https://uni.edu.tr/duyuru/s​nav",
    "https://uni.edu.tr/duyuru/s　nav",
    "HTTPS://uni.edu.tr/duyuru/sınav-takvimi",
])
def test_format_blank_characters_and_a_capital_scheme_in_a_target_are_refused(target: str) -> None:
    allow = LinkAllowlist.of(["https://uni.edu.tr/duyuru/sınav-takvimi", target])
    assert not allow.allows(target)
    assert kept_links(sanitize(f"[takvim]({target})", allow)) == []


# --- review round 4 ---------------------------------------------------------------------------------


def test_a_link_inside_a_placeholder_span_is_checked_when_tabs_change_the_line() -> None:
    out = sanitize("<foo" + "\t" * 300 + "[x](https://evil.example)>", ALLOW)
    assert kept_links(out) == [] and "evil" in out


def test_only_leading_tabs_become_spaces() -> None:
    assert sanitize("\ta\tb", ALLOW) == "   a\tb"


def test_a_leak_with_a_split_marker_is_reported_as_a_leak() -> None:
    from app.services.rag.grounding import Replace

    events, verifier = _verified("Kod QwErTyUiOpAsDfGh <<<i></i>NO_ANSWER>> [S1].")
    assert isinstance(events[-1], Replace) and verifier.leak == "canary"


# --- review round 6 ---------------------------------------------------------------------------------


def test_the_checked_text_holds_the_source_url_not_the_model_spelling() -> None:
    from app.services.guard.sanitizer import strip_markup

    allow = LinkAllowlist.of(["https://uni.edu.tr/duyuru/s%C4%B1nav"])
    assert strip_markup("[t](https://uni.edu.tr/duyuru/s%c4%b1nav/)", allow) == "[t](https://uni.edu.tr/duyuru/s%C4%B1nav)"


@pytest.mark.parametrize("pieces", [[" ", "\tkod"], ["a\n  ", "  kod"], ["a\n \t", "kod"]])
def test_indentation_split_over_pieces_never_opens_a_code_block(pieces: list[str]) -> None:
    joined = "".join(sanitize(p, ALLOW) for p in pieces)
    assert all(len(line) - len(line.lstrip(" ")) <= 3 for line in joined.split("\n"))


# --- review round 7 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "shown"), [
    ("[Öğrenci İşleri](mailto:oidb@uni.edu.tr)", "Öğrenci İşleri \\(oidb\\@uni.edu.tr\\)"),
    ("[Ara](tel:+902123835000)", "Ara"),
    ("[Eski sayfa](http://eski.uni.edu.tr/a)", "Eski sayfa \\(http\\://eski.uni.edu.tr/a\\)"),
    ("[oidb@uni.edu.tr](mailto:oidb@uni.edu.tr)", "oidb\\@uni.edu.tr"),
    ("[x](javascript:alert(1))", "\\[x\\]\\(javascript\\:alert\\(1\\)\\)"),
    ("[x](javascript:void)", "x"),
    ("[x](data:text/html,hi)", "x"),
])
def test_an_address_that_may_not_be_a_link_is_shown_as_text(text: str, shown: str) -> None:
    out = sanitize(text, ALLOW)
    assert out == shown and kept_links(out) == []


def test_an_unlinked_email_no_source_holds_is_masked() -> None:
    from app.services.rag.grounding import Delta

    events, verifier = _verified("Staj bürosu [yazın](mailto:gizli@kisi.example) [S1].")
    shown = "".join(e.text for e in events if isinstance(e, Delta))
    assert "gizli" not in shown
