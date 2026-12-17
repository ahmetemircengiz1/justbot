# covers: SEC-030, SEC-031, API-006, CON-031
"""Property tests for the conversation browser's input handling (#111): the filters bind the
cursor one to one, the preview is masked and bounded, a stored citation never yields an unsafe
link or an error."""

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from app.services.chat.conversations import (
    PREVIEW_CHARS,
    ConversationFilters,
    _citations,
    _Masker,
    _web_address,
)
from app.services.privacy import pii

BOT_IDS = st.one_of(st.none(), st.text(min_size=1, max_size=40))
FILTERS = st.builds(ConversationFilters, BOT_IDS, st.booleans(), st.booleans(), st.booleans())
INSTITUTIONS = st.sampled_from(["inst_" + "a" * 22, "inst_" + "b" * 22])


@given(FILTERS, FILTERS, INSTITUTIONS, INSTITUTIONS)
def test_each_filter_set_names_its_own_cursor(a: ConversationFilters, b: ConversationFilters, i: str, j: str) -> None:
    # A bot id is a public id (no slash), so the name parts cannot run into each other.
    if any(f.bot_public_id is not None and "/" in f.bot_public_id for f in (a, b)):
        return
    assert (a.list_name(i) == b.list_name(j)) == (a == b and i == j)


TCKN, EMAIL = "10000000146", "ali.veli@ornek.edu.tr"
WORDS = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=300)


@given(WORDS, WORDS)
# An e-mail across the cut: cut first, its local part would stay readable ("ali.veli@o").
@example("a" * 126, "")
def test_a_preview_is_masked_bounded_and_stable(head: str, tail: str) -> None:
    masker = _Masker(None)
    raw = f"{head} kimlik {TCKN} posta {EMAIL} son {tail}"  # words: a digit run never joins them
    preview = masker.preview(raw)
    assert TCKN not in preview and EMAIL not in preview and "ali.veli" not in preview
    assert len(preview) <= PREVIEW_CHARS + 1
    whole = pii.mask(raw).text
    assert preview.removesuffix("…") == whole[:PREVIEW_CHARS]
    assert masker.text(whole) == whole  # masking again changes nothing


VALUES = st.one_of(
    st.none(), st.booleans(), st.integers(), st.floats(allow_nan=True), st.text(max_size=60),
    st.lists(st.integers(), max_size=3),
)
CITATION = st.dictionaries(st.sampled_from(["title", "article_no", "page", "url", "snippet", "id"]), VALUES, max_size=6)


@given(st.one_of(VALUES, st.lists(st.one_of(CITATION, VALUES), max_size=8)))
def test_any_stored_citations_give_safe_entries_and_never_raise(raw) -> None:
    out = _citations(raw, _Masker(None))
    objects = [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []
    assert [c.n for c in out] == list(range(1, len(objects) + 1))
    for c in out:
        assert c.url is None or c.url.lower().startswith(("http://", "https://"))
        assert c.page is None or (isinstance(c.page, int) and not isinstance(c.page, bool))
        assert c.title is None or isinstance(c.title, str)


@given(st.text(max_size=80))
def test_only_web_addresses_pass(value: str) -> None:
    result = _web_address(value)
    assert result in (None, value)
    assert (result is not None) == value.lower().startswith(("http://", "https://"))
