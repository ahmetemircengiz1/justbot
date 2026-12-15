"""Property: which /admin/{page} addresses get the panel's shell (#106)."""

# covers: SEC-101

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from app.routers.panel_page import is_shell_path

segment = st.text(alphabet=st.characters(blacklist_characters="/"), max_size=20)


@given(rest=st.lists(segment, max_size=4).map("/".join), head=st.sampled_from(["api", "assets"]))
def test_api_and_asset_paths_never_get_the_shell(head: str, rest: str) -> None:
    assert not is_shell_path(head)
    assert not is_shell_path(f"{head}/{rest}")


@given(head=segment.filter(lambda s: s not in ("api", "assets")), rest=st.lists(segment, max_size=4).map("/".join))
def test_every_other_path_gets_it(head: str, rest: str) -> None:
    assert is_shell_path(head)
    assert is_shell_path(f"{head}/{rest}")
