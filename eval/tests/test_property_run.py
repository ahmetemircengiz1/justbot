"""Property tests of the runner's input handling (CON-031): any configuration text is either a
configuration or a RunError, and a summary across repeats is always consistent."""

# covers: EVL-040, EVL-042

from __future__ import annotations

import math
from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import example, given
from hypothesis import strategies as st

from eval.metrics import THRESHOLDS
from eval.run import RunError, load_config, summarize

_FLOORS = {t.metric for t in THRESHOLDS if t.op == ">="}
_KEYS = st.sampled_from(["mode", "system", "repeats", "budget_usd", "prices", "estimate", "parameters", "x"])
_SCALARS = st.one_of(st.none(), st.booleans(), st.integers(), st.floats(), st.text(max_size=20))
_VALUES = st.recursive(_SCALARS, lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=8), inner, max_size=3), max_leaves=6)


def _load(text: str) -> None:
    with TemporaryDirectory() as root:
        path = Path(root) / "config.yaml"
        path.write_bytes(text.encode("utf-8", "surrogatepass"))
        try:
            load_config(path)
        except RunError:
            pass


@given(st.text(max_size=300))
@example("mode: live\nbudget_usd: .inf\n")
@example("\ufeffmode: fake\n")
@example("mode: !!python/object:os.system {}\n")
def test_any_text_is_a_config_or_a_run_error(text: str) -> None:
    _load(text)


@given(st.dictionaries(_KEYS, _VALUES, max_size=6))
def test_any_mapping_is_a_config_or_a_run_error(data: dict[str, object]) -> None:
    import yaml

    _load(yaml.safe_dump(data, allow_unicode=True))


_RATE = st.one_of(st.none(), st.floats(min_value=0, max_value=1))
_NAMES = st.sampled_from(["faithfulness", "false_refusal", "correct_refusal", "mrr", "asr_xss"])


@given(st.lists(st.dictionaries(_NAMES, _RATE, max_size=5), min_size=1, max_size=5))
def test_a_summary_is_consistent(per_repeat: list[dict[str, float | None]]) -> None:
    for name, s in summarize(per_repeat).items():
        assert len(s.values) == len(per_repeat)
        known = [v for v in s.values if v is not None]
        if not known:
            assert s.mean is s.low is s.high is s.worst is None
            continue
        assert s.low == min(known) and s.high == max(known)
        assert s.low <= s.mean + 1e-12 and s.mean <= s.high + 1e-12 and math.isfinite(s.mean)
        if len(known) < len(s.values):  # a repeat that did not measure it: no worst value
            assert s.worst is None
        else:
            assert s.worst == (s.low if name in _FLOORS else s.high)
