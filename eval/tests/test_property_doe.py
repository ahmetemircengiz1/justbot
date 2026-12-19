"""Property tests of the DOE input handling and analysis (CON-031)."""

# covers: EVL-062

from __future__ import annotations

import math
from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import given
from hypothesis import strategies as st

from eval.doe import DoeError, analyze, fractional, full_factorial, read_results

_Y = st.floats(min_value=-1e3, max_value=1e3, allow_nan=False)


@given(st.text(max_size=400))
def test_any_csv_is_rows_or_a_doe_error(text: str) -> None:
    with TemporaryDirectory() as root:
        path = Path(root) / "r.csv"
        path.write_text(text, encoding="utf-8", errors="surrogatepass")
        try:
            rows = read_results(path, "y")
        except (DoeError, UnicodeDecodeError):
            return
        for run, value in rows:
            assert set(run.values()) <= {-1, 1} and isinstance(value, float)


@given(st.lists(_Y, min_size=32, max_size=32))
def test_a_replicated_fraction_decomposes_its_total(values: list[float]) -> None:
    runs = fractional()
    rows = [(run, values[i + 16 * rep]) for rep in range(2) for i, run in enumerate(runs)]
    a = analyze(runs, rows)
    assert a.error_ss is not None
    explained = sum(e.sum_of_squares for e in a.effects)
    assert math.isclose(explained + a.error_ss, a.total_ss, rel_tol=1e-9, abs_tol=1e-6)
    for e in a.effects:
        assert e.p is None or 0.0 <= e.p <= 1.0


@given(st.lists(_Y, min_size=64, max_size=64))
def test_an_unreplicated_full_factorial_never_raises(values: list[float]) -> None:
    runs = full_factorial()
    a = analyze(runs, list(zip(runs, values, strict=True)))
    assert a.lenth_pse is not None and a.lenth_pse >= 0 and all(math.isfinite(e.effect) for e in a.effects)
