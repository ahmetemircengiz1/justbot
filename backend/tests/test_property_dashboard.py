# covers: SEC-030, SEC-031, API-006, CON-031
"""Property tests for the dashboard's helpers (#112): the window is exactly `days` local days
ending today, a title list is masked, merged, bounded and ranked, whatever is stored."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from app.services.chat.dashboard import TITLE_CHARS, TOP_DOCUMENTS, WINDOWS, Prices, merge_titles, window
from app.services.privacy import pii

ZONES = st.sampled_from(["Europe/Istanbul", "UTC", "America/New_York", "Pacific/Kiritimati", "Not/AZone"])
NOWS = st.datetimes(min_value=datetime(2000, 1, 1), max_value=datetime(2100, 1, 1), timezones=st.just(UTC))


@given(st.sampled_from(WINDOWS), NOWS, ZONES)
def test_the_window_is_the_last_local_days_ending_today(days: int, now: datetime, zone: str) -> None:
    w = window(days, now, zone)
    tz = ZoneInfo(zone) if zone != "Not/AZone" else ZoneInfo("UTC")
    assert w.last_day == now.astimezone(tz).date()
    assert (w.last_day - w.first_day).days == days - 1
    assert w.since <= now < w.until
    assert w.since.astimezone(tz).date() == w.first_day and w.since.astimezone(tz).hour == 0
    assert w.until.astimezone(tz).date() == w.last_day + timedelta(days=1)


@pytest.mark.parametrize("days", [0, 1, 14, 31, -7])
def test_only_the_two_windows_are_known(days: int) -> None:
    with pytest.raises(ValueError):
        window(days, datetime(2026, 12, 7, tzinfo=UTC), "UTC")


TCKN, EMAIL = "10000000146", "ali.veli@ornek.edu.tr"
TITLES = st.one_of(
    st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=400),
    st.none(),
    st.integers(),
    st.sampled_from([f"Liste {TCKN}", f"İletişim {EMAIL}", "Yönetmelik", "Yönetmelik", "   "]),
)
BOTS = st.sampled_from([("bot_" + "a" * 22, "Öğrenci İşleri"), ("bot_" + "b" * 22, "Kütüphane")])
ROWS = st.lists(
    st.builds(lambda bot, title, n: (*bot, title, n), BOTS, TITLES, st.integers(min_value=1, max_value=10_000)), max_size=30
)
B = ("bot_" + "a" * 22, "Öğrenci İşleri")


@given(ROWS)
@example([(*B, "a" * 190 + EMAIL, 1)])  # an e-mail across the cut stays masked
@example([(*B, f"Liste {TCKN}", 2), (*B, f"Liste {TCKN}", 3)])
@example([(*B, "\x1b", 1)])  # nothing left after normalizing: not a title
def test_titles_are_masked_merged_bounded_and_ranked(rows) -> None:
    out = merge_titles(rows, None)
    assert len(out) <= TOP_DOCUMENTS
    assert len({(d.bot_public_id, d.title) for d in out}) == len(out)
    for d in out:
        assert len(d.title) <= TITLE_CHARS
        assert TCKN not in d.title and EMAIL not in d.title
        assert d.title.strip()
        assert pii.mask(d.title).text == d.title or d.title.endswith("…")
        assert d.title == d.title.strip()
    counts = [d.answers for d in out]
    assert counts == sorted(counts, reverse=True)
    total = sum(c for _, _, t, c in rows if isinstance(t, str) and pii.mask(t).text.strip())
    assert sum(counts) <= total
    if len(out) < TOP_DOCUMENTS:
        assert sum(counts) == total


TOKENS = st.integers(min_value=0, max_value=10**12)
PRICE = st.integers(min_value=0, max_value=10**9)


@given(TOKENS, TOKENS, PRICE, PRICE)
def test_the_cost_is_absent_without_a_price_and_exact_with_one(tin: int, tout: int, pin: int, pout: int) -> None:
    cost = Prices(pin, pout).cost(tin, tout)
    if pin == 0 or pout == 0:
        assert cost is None
        return
    exact = (tin * pin + tout * pout) / 1_000_000
    assert cost is not None and cost >= 0 and abs(cost - exact) <= 0.5
