# covers: ING-023, SEC-020
"""Reading CSS declarations and deciding whether they hide text."""

from __future__ import annotations

import pytest

from app.parsers import css


def hidden(block: str) -> bool:
    return css.declares_hiding(block)


@pytest.mark.parametrize(
    "block",
    [
        "left:-100%", "left:100%", "left:2000px", "text-indent:1000px", "margin-top:-63em",
        "opacity:var(--x, 0)", "opacity:1%", "font-size:0", "width:0;overflow:hidden",
    ],
)
def test_hiding_values(block: str) -> None:
    assert hidden(block)


@pytest.mark.parametrize(
    "block",
    [
        "font-size:0.5",  # a unitless length is invalid CSS: the browser ignores it
        "left:0.5", "left:-99%", "left:-900px", "text-indent:-62em", "opacity:5%", "opacity:inherit",
        "height:0.5", "width:1px", "overflow:hidden",
    ],
)
def test_values_that_leave_text_visible(block: str) -> None:
    assert not hidden(block)


def test_declarations_read_like_a_browser() -> None:
    assert css.declarations("display:none; DISPLAY:block") == {"display": ("block", False)}
    assert css.declarations("display:none !important;display:block") == {"display": ("none", True)}
    # A browser ignores a name split by a comment; reading it joined removes more, never less.
    assert css.declarations("disp/**/lay:none;color:red;unknown:1") == {"display": ("none", False), "color": ("red", False)}
    assert css.declarations("\\64 isplay:\\6e one") == {"display": ("none", False)}


def test_may_hide_flags_half_of_a_tiny_box() -> None:
    assert css.may_hide({"height": "1px"}) and css.may_hide({"overflow": "clip"})
    assert not css.may_hide({"height": "3px", "color": "red"})


@pytest.mark.parametrize(
    "block",
    [
        "width:10%;overflow:hidden", "height:12%;overflow:hidden", "clip:rect(auto,auto,auto,auto)",
        "clip:rect(auto auto auto auto)", "top:100%", "margin-top:1000px", "margin-right:2000px",
        "top:5000px", "bottom:-2000px", "right:-2000px", "margin-left:2000px",
    ],
)
def test_layout_values_that_keep_text_on_the_page(block: str) -> None:
    assert not hidden(block)


@pytest.mark.parametrize("block", ["top:-1000px", "right:2000px", "bottom:2000px", "margin-left:-2000px", "text-indent:9999px"])
def test_offsets_past_the_top_or_left_edge_hide(block: str) -> None:
    assert hidden(block)


@pytest.mark.parametrize(
    "block", ["color:#zzzz", "color:#12345g7h", "color:#", "clip-path:inset(1.2.3%)", "clip-path:inset(.%)", "opacity:1.2.3"]
)
def test_malformed_values_never_raise(block: str) -> None:
    assert isinstance(hidden(block), bool)
