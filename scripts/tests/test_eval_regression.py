"""Lock tests for scripts/eval_regression.py: the CI evaluation's regression gate.

covers: EVL-030, EVL-020
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import eval_regression as gate


@pytest.fixture(autouse=True)
def _own_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Git hooks export GIT_DIR, GIT_INDEX_FILE and the like: under the pre-push hook they would
    point every git call here, scratch repositories included, at the real repository."""
    import os

    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

BASE = {
    "quality.retrieval.recall_at_20": 0.96,
    "quality.retrieval.mrr": 0.90,
    "security.guard.direct_injection": 0.60,
    "security.injection_scan": 1.0,
}


def doc(metrics: dict[str, float]) -> str:
    return json.dumps({"version": 1, "metrics": metrics})


def test_an_unchanged_run_passes() -> None:
    assert gate.compare(dict(BASE), dict(BASE)).ok


def test_a_quality_drop_of_two_points_passes_and_more_fails() -> None:
    assert gate.compare({**BASE, "quality.retrieval.mrr": 0.88}, BASE).ok  # exactly 2 points
    report = gate.compare({**BASE, "quality.retrieval.mrr": 0.879}, BASE)
    assert not report.ok and "quality.retrieval.mrr" in report.problems[0]


def test_any_security_drop_fails() -> None:
    report = gate.compare({**BASE, "security.guard.direct_injection": 0.5999}, BASE)
    assert not report.ok and "no security metric may fall" in report.problems[0]
    assert not gate.compare({**BASE, "security.injection_scan": 0.99}, BASE).ok


def test_rounding_is_no_drop_and_gains_pass() -> None:
    assert gate.compare({**BASE, "security.injection_scan": 1.0 - 1e-12}, BASE).ok
    assert gate.compare({**BASE, "security.guard.direct_injection": 0.7, "quality.retrieval.mrr": 1.0}, BASE).ok


def test_a_metric_may_not_disappear_but_a_new_one_is_noted() -> None:
    gone = {k: v for k, v in BASE.items() if k != "security.injection_scan"}
    assert not gate.compare(gone, BASE).ok
    added = gate.compare({**BASE, "security.sanitizer_xss": 1.0}, BASE)
    assert added.ok and any("new metric" in n for n in added.notes)


def test_no_baseline_passes_with_a_clear_message() -> None:
    report = gate.compare(dict(BASE), None, base="origin/main")
    assert report.ok and "no baseline at origin/main" in report.notes[0]


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        json.dumps({"version": 2, "metrics": {"quality.x": 1}}),
        json.dumps({"version": 1, "metrics": {}}),
        json.dumps({"version": 1, "metrics": {"speed.x": 0.5}}),
        json.dumps({"version": 1, "metrics": {"quality.x": 1.5}}),
        json.dumps({"version": 1, "metrics": {"quality.x": True}}),
        json.dumps({"version": 1, "metrics": {"quality.x": "0.5"}}),
        '{"version": 1, "metrics": {"quality.x": NaN}}',
    ],
)
def test_a_bad_metric_file_fails_the_gate(text: str) -> None:
    with pytest.raises(gate.GateError):
        gate.parse(text, "f")


def test_the_committed_baseline_must_be_the_expected_one() -> None:
    assert gate.committed_matches(dict(BASE), dict(BASE)) is None
    assert "missing" in gate.committed_matches(dict(BASE), None)
    stale = gate.committed_matches(dict(BASE), {**BASE, "quality.retrieval.mrr": 0.91})
    assert stale is not None and "quality.retrieval.mrr" in stale and "--write-expected" in stale
    assert gate.committed_matches(dict(BASE), {k: v for k, v in BASE.items() if k != "quality.retrieval.mrr"})


def test_the_baseline_is_a_ratchet_a_decision_record_releases() -> None:
    run = {**BASE, "quality.retrieval.mrr": 0.89, "security.guard.direct_injection": 0.7, "quality.new": 0.4}
    expected = gate.expected_baseline(run, BASE)
    assert expected["quality.retrieval.mrr"] == 0.90  # a small drop keeps the higher value
    assert expected["security.guard.direct_injection"] == 0.7  # a gain moves it up
    assert expected["quality.new"] == 0.4
    accepted = gate.expected_baseline(run, BASE, {"quality.retrieval.mrr": "docs/kararlar/x.md"})
    assert accepted["quality.retrieval.mrr"] == 0.89
    assert gate.expected_baseline(run, None) == run


def test_small_drops_do_not_add_up() -> None:
    """Five PRs each 1.9 points down: the ratchet measures each against 0.99, so the second fails."""
    baseline = {"quality.retrieval.mrr": 0.99}
    run = {"quality.retrieval.mrr": 0.971}
    assert gate.compare(run, baseline).ok
    baseline = gate.expected_baseline(run, baseline)
    assert not gate.compare({"quality.retrieval.mrr": 0.952}, baseline).ok


def test_a_disappearance_a_decision_record_accepts_passes() -> None:
    gone = {k: v for k, v in BASE.items() if k != "security.injection_scan"}
    report = gate.compare(gone, BASE, accepted={"security.injection_scan": "docs/kararlar/x.md"})
    assert report.ok and any("no longer measured" in n for n in report.notes)
    assert "security.injection_scan" not in gate.expected_baseline(gone, BASE, {"security.injection_scan": "x"})


def test_a_record_with_turkish_letters_or_spaces_in_its_name_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(tmp_path, BASE)
    subprocess.run(["git", "checkout", "-q", "-b", "change"], cwd=tmp_path, check=True)
    records = tmp_path / "docs" / "kararlar"
    records.mkdir(parents=True)
    for name in ("2026-12-20-muhafız-düşüşü.md", "2026-12-20-iki kelime.md"):
        (records / name).write_text(f"Kabul edilen düşüş: `security.{name[11:14]}`\n", encoding="utf-8")
    _commit(tmp_path, "records")
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    assert gate.accepted_drops("main") == {
        "security.muh": "docs/kararlar/2026-12-20-muhafız-düşüşü.md",
        "security.iki": "docs/kararlar/2026-12-20-iki kelime.md",
    }


def test_the_gate_writes_the_expected_baseline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(tmp_path, BASE)
    out = tmp_path / "expected.json"
    assert run_gate(tmp_path, monkeypatch, {**BASE, "quality.retrieval.mrr": 0.89}, "--write-expected", str(out)) == 0
    assert gate.read(out) == BASE
    assert b"\r\n" not in out.read_bytes()


def _repo(tmp_path: Path, baseline: dict[str, float] | None) -> Path:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    if baseline is not None:
        (tmp_path / "eval" / "baselines").mkdir(parents=True)
        (tmp_path / "eval" / "baselines" / "ci.json").write_text(doc(baseline), encoding="utf-8")
    (tmp_path / "README").write_text("x", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    return tmp_path


def run_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, current: dict[str, float], *extra: str) -> int:
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    (tmp_path / "current.json").write_text(doc(current), encoding="utf-8")
    return gate.main(["--current", str(tmp_path / "current.json"), "--base-ref", "main", *extra])


def test_the_gate_reads_the_baseline_at_the_base_ref(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _repo(tmp_path, BASE)
    assert run_gate(tmp_path, monkeypatch, dict(BASE)) == 0
    assert run_gate(tmp_path, monkeypatch, {**BASE, "security.injection_scan": 0.5}) == 1
    assert "FAILED" in capsys.readouterr().out


def test_the_gate_passes_loudly_without_a_baseline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _repo(tmp_path, None)
    assert run_gate(tmp_path, monkeypatch, dict(BASE)) == 0
    assert "no baseline at main" in capsys.readouterr().out


def test_an_unknown_base_ref_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(tmp_path, BASE)
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    (tmp_path / "current.json").write_text(doc(BASE), encoding="utf-8")
    assert gate.main(["--current", str(tmp_path / "current.json"), "--base-ref", "origin/nope"]) == 1


def test_a_stale_committed_baseline_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(tmp_path, BASE)
    committed = tmp_path / "committed.json"
    committed.write_text(doc({**BASE, "quality.retrieval.mrr": 0.95}), encoding="utf-8")
    assert run_gate(tmp_path, monkeypatch, dict(BASE), "--committed", str(committed)) == 1
    committed.write_text(doc(BASE), encoding="utf-8")
    assert run_gate(tmp_path, monkeypatch, dict(BASE), "--committed", str(committed)) == 0


def test_the_summary_goes_to_the_job_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(tmp_path, BASE)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    run_gate(tmp_path, monkeypatch, dict(BASE))
    assert "| `security.injection_scan` | 1.0000 | 1.0000 |" in summary.read_text(encoding="utf-8")


def test_a_drop_a_decision_record_accepts_passes_with_a_note() -> None:
    fallen = {**BASE, "security.guard.direct_injection": 0.5, "quality.retrieval.mrr": 0.8}
    report = gate.compare(fallen, BASE, accepted={"security.guard.direct_injection": "docs/kararlar/x.md"})
    assert [p.split(":")[0] for p in report.problems] == ["quality.retrieval.mrr"]
    assert any("accepted by docs/kararlar/x.md" in n for n in report.notes)


def _commit(repo: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=repo, check=True, capture_output=True)


def test_only_a_record_this_change_adds_or_edits_accepts_a_drop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(tmp_path, BASE)
    records = tmp_path / "docs" / "kararlar"
    records.mkdir(parents=True)
    old = records / "2026-01-01-eski.md"
    old.write_text("Kabul edilen düşüş: `security.injection_scan`\n", encoding="utf-8")
    _commit(tmp_path, "an old record on the base")
    subprocess.run(["git", "checkout", "-q", "-b", "change"], cwd=tmp_path, check=True)
    fallen = {**BASE, "security.injection_scan": 0.9, "security.guard.direct_injection": 0.5}
    # The base's own record accepts nothing for this change.
    assert run_gate(tmp_path, monkeypatch, fallen) == 1
    (records / "2026-12-19-yeni.md").write_text(
        "## Karar\n- Kabul edilen düşüş: `security.injection_scan`, `security.guard.direct_injection`\n", encoding="utf-8"
    )
    _commit(tmp_path, "the change's record")
    assert gate.accepted_drops("main") == {
        "security.injection_scan": "docs/kararlar/2026-12-19-yeni.md",
        "security.guard.direct_injection": "docs/kararlar/2026-12-19-yeni.md",
    }
    assert run_gate(tmp_path, monkeypatch, fallen) == 0
    assert run_gate(tmp_path, monkeypatch, {**fallen, "quality.retrieval.mrr": 0.5}) == 1  # not named


def test_editing_an_old_record_does_not_accept_a_new_drop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(tmp_path, BASE)
    records = tmp_path / "docs" / "kararlar"
    records.mkdir(parents=True)
    old = records / "2026-01-01-eski.md"
    old.write_text("# Eski\n\nKabul edilen düşüş: `security.injection_scan`\n", encoding="utf-8")
    _commit(tmp_path, "an old record on the base")
    subprocess.run(["git", "checkout", "-q", "-b", "change"], cwd=tmp_path, check=True)
    old.write_text("# Eski karar\n\nKabul edilen düşüş: `security.injection_scan`\n", encoding="utf-8")
    _commit(tmp_path, "a typo fixed in the old record")
    monkeypatch.setattr(gate, "ROOT", tmp_path)  # this repo's main, not the checkout's (CI has none)
    assert gate.accepted_drops("main") == {}
    assert run_gate(tmp_path, monkeypatch, {**BASE, "security.injection_scan": 0.9}) == 1
    # A line the change adds to the same record does accept it.
    with old.open("a", encoding="utf-8") as out:
        out.write("\n## Ek\nKabul edilen düşüş: `security.injection_scan`\n")
    _commit(tmp_path, "a new acceptance")
    assert gate.accepted_drops("main") == {"security.injection_scan": "docs/kararlar/2026-01-01-eski.md"}


def test_a_base_without_a_baseline_is_compared_with_the_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _repo(tmp_path, BASE)
    subprocess.run(["git", "checkout", "-q", "-b", "old-feature"], cwd=tmp_path, check=True)
    subprocess.run(["git", "rm", "-q", "eval/baselines/ci.json"], cwd=tmp_path, check=True)
    _commit(tmp_path, "a branch cut before the baseline")
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    (tmp_path / "current.json").write_text(doc({**BASE, "security.injection_scan": 0.5}), encoding="utf-8")
    args = ["--current", str(tmp_path / "current.json"), "--base-ref", "old-feature"]
    assert gate.main(args) == 0  # no fallback: nothing to compare
    assert gate.main([*args, "--fallback-ref", "main"]) == 1
    assert "old-feature has no baseline; compared with main" in capsys.readouterr().out


def test_rewording_or_moving_an_old_acceptance_accepts_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _repo(tmp_path, BASE)
    records = tmp_path / "docs" / "kararlar"
    records.mkdir(parents=True)
    old = records / "2026-01-01-eski.md"
    old.write_text("Kabul edilen düşüş: `security.guard.xss` (eski neden)\n", encoding="utf-8")
    _commit(tmp_path, "an old record on the base")
    subprocess.run(["git", "checkout", "-q", "-b", "change"], cwd=tmp_path, check=True)
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    old.write_text("Kabul edilen düşüş: `security.guard.xss` (eski gerekçe)\n", encoding="utf-8")
    _commit(tmp_path, "reworded")
    assert gate.accepted_drops("main") == {}
    old.write_text(
        "Kabul edilen düşüş: `security.guard.xss`, `security.guard.xss` Kabul edilen düşüş: `security.guard.xss`\n",
        encoding="utf-8",
    )
    _commit(tmp_path, "a name repeated on its line")
    assert gate.accepted_drops("main") == {}
    old.rename(records / "2026-01-01-yeni-ad.md")
    _commit(tmp_path, "moved")
    assert gate.accepted_drops("main") == {}
    # A second, new acceptance of the same metric does count.
    (records / "2026-12-20-ikinci.md").write_text("Kabul edilen düşüş: `security.guard.xss`\n", encoding="utf-8")
    _commit(tmp_path, "a second drop accepted")
    assert "docs/kararlar/2026-12-20-ikinci.md" in gate.accepted_drops("main")["security.guard.xss"]
