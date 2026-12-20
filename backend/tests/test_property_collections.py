# covers: ING-110
"""The operator's collection key and official URL are checked before anything is stored, exactly
as the database would."""

from __future__ import annotations

import re

from hypothesis import example, given
from hypothesis import strategies as st

from app.services.content.collections import valid_key, valid_official_url

DATABASE_KEY = re.compile(r"[a-z0-9][a-z0-9-]{1,63}")


@given(st.text(max_size=80))
@example("kvkk")
@example("-kvkk")
@example("k")
@example("a" * 65)
@example("KVKK")
def test_a_key_is_valid_exactly_when_the_database_takes_it(key: str) -> None:
    assert valid_key(key) == bool(DATABASE_KEY.fullmatch(key))


@given(st.text(max_size=120))
@example("https://www.mevzuat.gov.tr/")
@example("http://example.org")
@example("https://a b")
def test_an_official_url_is_https_and_plain(url: str) -> None:
    if valid_official_url(url):
        assert url.startswith("https://") and len(url) <= 2000
        assert all(c.isprintable() and c != " " for c in url)
