# covers: SEC-024, SEC-025
"""Properties of the sanitizer: any input leaves in the allowed grammar, sanitizing is
idempotent, every kept link is allowed, and pieces sanitized one by one stay in the grammar
when joined."""

from __future__ import annotations

import re

from hypothesis import example, given
from hypothesis import strategies as st

from app.services.guard.sanitizer import LinkAllowlist, kept_links, sanitize

ALLOW = LinkAllowlist.of(["https://www.yildiz.edu.tr/ogrenci/staj"], ["yildiz.edu.tr"])
SPECIAL = set("\\`[]()<>#!|~=&:@")
_KEPT = re.compile(
    r"\[[^\[\]\n]+\]\(https://[^\s()<>]+\)"  # a link (checked against the allowlist separately)
    r"|\[S[0-9]{1,3}(?:[ \t]*[,;\-–][ \t]*S[0-9]{1,3})*\]|\[[A-Z][A-Z_]{1,30}\]"  # citation, mask
    r"|\\[!-/:-@\[-`{-~]"  # an escaped character
)
_RULE = re.compile(r"([-*_])(?:[ \t]*\1)*[ \t]*")

_TOKENS = list("ab1 \t\n-*_+.#>`[]()<>!|~=&:@/\\\"'S") + [
    "https://", "www.", "javascript:", "<!--", "-->", "[S1]", "](", "![", "yildiz.edu.tr", "evil.example",
    "https://www.yildiz.edu.tr/ogrenci/staj", "[TELEFON]",
]
markdownish = st.lists(
    st.sampled_from(_TOKENS) | st.characters(codec="utf-8", exclude_categories=("Cs",)), max_size=80
).map("".join)


def _in_grammar(text: str) -> bool:
    for line in text.split("\n"):
        body = line.lstrip(" ")
        if len(line) - len(body) > 3 or "\t" in line[: len(line) - len(body) + 1] or _RULE.fullmatch(body.rstrip("\r")):
            return False
        rest = _KEPT.sub("a", line)
        if any(c in SPECIAL for c in rest) or re.search(r"(?i)w\.", rest):
            return False
    return True


@given(markdownish)
@example("[a](https://www.yildiz.edu.tr/ogrenci/staj) ![b](https://evil.example/x.png) <i>c</i>")
@example("\\\n---")
@example("www\\.")
def test_any_input_leaves_in_the_allowed_grammar_and_is_idempotent(text: str) -> None:
    once = sanitize(text, ALLOW)
    assert _in_grammar(once), once
    assert sanitize(once, ALLOW) == once
    assert all(ALLOW.allows(target) for target in kept_links(once))


@given(markdownish, st.lists(st.integers(0, 200), max_size=6))
def test_pieces_sanitized_apart_stay_in_the_grammar_when_joined(text: str, cuts: list[int]) -> None:
    at = sorted({min(c, len(text)) for c in cuts} | {0, len(text)})
    joined = "".join(sanitize(text[a:b], ALLOW) for a, b in zip(at, at[1:]))
    assert _in_grammar(joined), joined
    assert all(ALLOW.allows(target) for target in kept_links(joined))
