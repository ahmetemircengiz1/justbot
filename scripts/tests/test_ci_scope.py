"""scripts/ci_scope.py: a change runs every job it can break, and main repeats no proven run (#143)."""

import json
import re
import subprocess
from pathlib import Path

import ci_scope
import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("files", "jobs"),
    [
        (["docs/specs/00-x.md", "CHANGES.md", ".claude/rules/ops.md", "scripts/check_rules.py"], set()),
        (["backend/app/main.py"], {"backend", "eval", "image"}),
        (["backend/tests/test_bots.py"], {"backend", "eval"}),
        (["backend/app/static/panel/index.html"], {"backend", "panel"}),
        (["backend/app/static/loader/v1/widget.js"], {"backend", "widget"}),
        (["panel/src/App.tsx", "docs/x.md"], {"panel"}),
        (["widget/loader-release.json"], {"backend", "widget"}),
        (["parser/app/runner.py"], {"backend", "parser", "image"}),
        (["reranker/Dockerfile"], {"backend", "reranker"}),
        (["eval/sets/security/attacks.jsonl"], {"backend", "eval"}),
        (["docker-compose.yml"], {"backend", "image"}),
        ([], set()),
        # CI itself, the scope rules, and anything unknown.
        ([".github/workflows/ci.yml"], set(ci_scope.JOBS)),
        (["scripts/ci_scope.py"], set(ci_scope.JOBS)),
        (["scripts/build_breached_list.py"], set(ci_scope.JOBS)),
        (["new-area/file.py"], set(ci_scope.JOBS)),
        ([".gitattributes"], set(ci_scope.JOBS)),
    ],
)
def test_scope(files: list[str], jobs: set[str]) -> None:
    assert ci_scope.scope(files) == jobs


@given(st.lists(st.text(max_size=40)), st.lists(st.text(max_size=40)))
def test_more_files_never_run_less(some: list[str], more: list[str]) -> None:
    assert ci_scope.scope(some) <= ci_scope.scope(some + more)


@given(st.text(min_size=1, max_size=60))
def test_a_path_no_rule_knows_runs_everything(path: str) -> None:
    known = any(path == rule or (rule.endswith("/") and path.startswith(rule)) for rule, _ in ci_scope.RULES)
    assert known or ci_scope.scope([path]) == ci_scope.ALL


def test_every_rule_names_something_that_exists() -> None:
    for rule, _ in ci_scope.RULES:
        assert (REPO / rule).exists(), rule


def test_the_workflow_asks_the_scope_for_every_job_and_the_cheap_checks_always_run() -> None:
    jobs = dict(WORKFLOW["jobs"])
    rules = jobs.pop("rules")
    assert "if" not in rules and set(rules["outputs"]) == set(jobs) == set(ci_scope.JOBS)
    for name, job in jobs.items():
        assert rules["outputs"][name] == f"${{{{ steps.scope.outputs.{name} }}}}"
        assert job["needs"] == "rules" and job["if"] == f"needs.rules.outputs.{name} == 'true'"
    ran = " ".join(step.get("run", "") for step in rules["steps"])
    for check in ("gitleaks", "check_rules.py --all", "scripts/tests", "ci_scope.py"):
        assert check in ran
    assert not any("if" in step for step in rules["steps"] if step.get("name") != "Branch name")


def test_the_workflow_tells_the_scope_what_it_needs() -> None:
    assert WORKFLOW["run-name"].startswith("CI (${{ github.base_ref || github.ref_name }}) ")
    step = next(s for s in WORKFLOW["jobs"]["rules"]["steps"] if s.get("id") == "scope")
    assert step["env"]["BEFORE_SHA"] == "${{ github.event.before }}"
    assert step["env"]["EVENT_NAME"] == "${{ github.event_name }}"


def test_the_backend_job_covers_every_file_its_tests_read() -> None:
    """A test that starts reading another area must put that area in the scope of `backend`."""
    reads: set[str] = set()
    for file in (REPO / "backend" / "tests").glob("*.py"):
        text = file.read_text(encoding="utf-8")
        for parts in re.findall(r'(?:\b(?:ROOT|REPO)|parents\[2\]\)?)((?:\s*/\s*"[^"]+")+)', text):
            reads.add("/".join(re.findall(r'"([^"]+)"', parts)))
    reads.discard(".env")  # the developer's own file; CI has none
    assert {"docker-compose.yml", "parser/app", "widget/loader-release.json"} <= reads  # the pattern still finds them
    for path in reads:
        probe = path + "/x" if (REPO / path).is_dir() else path
        assert "backend" in ci_scope.jobs_for(probe), path


# --- main repeats no run it can prove ---------------------------------------


@pytest.fixture
def green_main(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci_scope, "runs_of", lambda sha, repository: None)
    monkeypatch.setattr(ci_scope, "main_green", lambda reply, sha: True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import os

    for name in [n for n in os.environ if n.startswith("GIT_")]:  # a git hook exports GIT_DIR
        monkeypatch.delenv(name)
    monkeypatch.setattr(ci_scope, "ROOT", tmp_path)
    run(tmp_path, "init", "-q", "-b", "main")
    run(tmp_path, "config", "user.email", "t@example.test")
    run(tmp_path, "config", "user.name", "t")
    commit(tmp_path, "docs/a.md")
    return tmp_path


def run(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, name: str, text: str = "x") -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    run(repo, "add", "-A")
    run(repo, "commit", "-q", "-m", name)
    return run(repo, "rev-parse", "HEAD")


def branch_and_merge(repo: Path, *, main_moves: bool) -> str:
    run(repo, "checkout", "-q", "-b", "feat/x")
    head = commit(repo, "panel/a.ts")
    run(repo, "checkout", "-q", "main")
    if main_moves:
        commit(repo, "backend/b.py")
    run(repo, "merge", "-q", "--no-ff", "-m", "merge", "feat/x")
    return head


def test_an_up_to_date_merge_has_a_tested_head(repo: Path) -> None:
    head = branch_and_merge(repo, main_moves=False)
    assert ci_scope.merged_head("HEAD") == head


def test_a_merge_over_a_moved_main_has_none(repo: Path) -> None:
    branch_and_merge(repo, main_moves=True)
    assert ci_scope.merged_head("HEAD") is None


def test_a_merge_changed_by_hand_or_a_plain_commit_has_none(repo: Path) -> None:
    branch_and_merge(repo, main_moves=False)
    (repo / "panel/a.ts").write_text("changed in the merge", encoding="utf-8")
    run(repo, "commit", "-q", "-a", "--amend", "--no-edit")
    assert ci_scope.merged_head("HEAD") is None
    commit(repo, "docs/c.md")
    assert ci_scope.merged_head("HEAD") is None


def push(repo: Path, before: str = "HEAD^1") -> set[str]:
    return set(ci_scope.decide("push", "o/r", run(repo, "rev-parse", before))[0])


def test_a_proven_merge_runs_nothing_more_and_an_unproven_one_its_change(repo: Path, green_main, monkeypatch) -> None:
    branch_and_merge(repo, main_moves=False)
    monkeypatch.setattr(ci_scope, "already_tested", lambda commit, repository: True)
    assert push(repo) == set()
    monkeypatch.setattr(ci_scope, "already_tested", lambda commit, repository: False)
    assert push(repo) == {"panel"}


def test_a_push_of_several_commits_counts_them_all(repo: Path, green_main, monkeypatch) -> None:
    commit(repo, "reranker/a.py")
    branch_and_merge(repo, main_moves=False)
    monkeypatch.setattr(ci_scope, "already_tested", lambda commit, repository: True)
    assert push(repo, "HEAD^1^1") == {"backend", "reranker", "panel"}  # the proof covers the merge only


@pytest.mark.parametrize("before", ["", "0" * 40, "HEAD^1", "f" * 40])
def test_a_push_from_an_unknown_tip_runs_everything(repo: Path, green_main, monkeypatch, before: str) -> None:
    branch_and_merge(repo, main_moves=False)
    monkeypatch.setattr(ci_scope, "already_tested", lambda commit, repository: True)
    assert ci_scope.decide("push", "o/r", before)[0] == ci_scope.ALL


def test_a_pull_request_run_after_its_merge_runs_everything(repo: Path) -> None:
    """Its diff against main is empty by then, and its green run would be main's proof."""
    branch_and_merge(repo, main_moves=False)
    run(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert ci_scope.decide("pull_request", "o/r")[0] == ci_scope.ALL


def test_a_pull_request_is_measured_against_main_not_its_base(repo: Path) -> None:
    """Stacked: its base may become main later, with no new run."""
    run(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    run(repo, "checkout", "-q", "-b", "feat/base")
    commit(repo, "reranker/a.py")
    run(repo, "checkout", "-q", "-b", "feat/top")
    commit(repo, "panel/a.ts")
    run(repo, "checkout", "-q", "feat/base")
    run(repo, "merge", "-q", "--no-ff", "-m", "merge", "feat/top")
    assert ci_scope.decide("pull_request", "o/r")[0] == {"panel", "backend", "reranker"}


def test_what_main_gained_is_not_the_pull_requests_change(repo: Path) -> None:
    run(repo, "checkout", "-q", "-b", "feat/docs")
    commit(repo, "docs/b.md")
    run(repo, "checkout", "-q", "main")
    commit(repo, "reranker/a.py")
    run(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    run(repo, "merge", "-q", "--no-ff", "-m", "merge", "feat/docs")  # as GitHub's test merge
    assert ci_scope.decide("pull_request", "o/r")[0] == set()


def test_the_scope_rules_are_a_security_surface() -> None:
    import security_surface

    assert "infra" in security_surface.classes_for("scripts/ci_scope.py")


def test_a_moved_file_counts_at_its_old_path(repo: Path) -> None:
    commit(repo, "parser/a.py", "same text " * 50)
    (repo / "docs").mkdir(exist_ok=True)
    run(repo, "mv", "parser/a.py", "docs/a.py")
    run(repo, "commit", "-q", "-m", "move")
    assert ci_scope.changed_files("HEAD^1", "HEAD") == ["docs/a.py", "parser/a.py"]


@pytest.mark.parametrize("event", ["pull_request", "push", "workflow_dispatch", ""])
def test_a_change_that_cannot_be_read_runs_everything(repo: Path, event: str) -> None:
    assert ci_scope.decide(event, "o/r")[0] == ci_scope.ALL  # one commit, no parent, no origin/main


def a_run(number: int = 1, **over: object) -> dict[str, object]:
    return {"head_sha": "h", "event": "pull_request", "run_number": number, "status": "completed",
            "conclusion": "success", "display_title": "CI (main) feat: x (#1)"} | over


@pytest.mark.parametrize(
    ("runs", "expected"),
    [
        ([a_run()], True),
        ([a_run(1, conclusion="failure"), a_run(2)], True),
        ([a_run(1), a_run(2, conclusion="failure")], False),  # the newest counts
        ([a_run(1), a_run(2, status="in_progress", conclusion=None)], False),
        ([a_run(conclusion="cancelled")], False),
        ([a_run(head_sha="other")], False),
        ([a_run(event="push")], False),
        ([a_run(display_title="CI (feat/base) CI (main) x")], False),  # stacked: merged with another base
        ([a_run(display_title="CI (main)) x")], False),
        ([a_run(display_title=None)], False),
        ([a_run(), a_run(run_number=None)], False),
        ([], False),
    ],
)
def test_green(runs: list[dict[str, object]], expected: bool) -> None:
    assert ci_scope.pull_request_green({"workflow_runs": runs}, "h") is expected


@given(st.recursive(st.none() | st.booleans() | st.integers() | st.text(), lambda c: st.lists(c) | st.dictionaries(st.text(), c)))
def test_green_refuses_any_other_reply(reply: object) -> None:
    for check in (ci_scope.pull_request_green, ci_scope.main_green):
        assert check(reply, "h") is False
        assert check({"workflow_runs": reply}, "h") is False


@pytest.mark.parametrize("fails", ["exit", "json", "missing", "timeout"])
def test_an_unreachable_api_proves_nothing(repo: Path, monkeypatch, fails: str) -> None:
    branch_and_merge(repo, main_moves=False)
    real = subprocess.run

    def fake(args, **kwargs):
        if args[0] != "gh":
            return real(args, **kwargs)
        if fails == "missing":
            raise FileNotFoundError("gh")
        if fails == "timeout":
            raise subprocess.TimeoutExpired(args, 60)
        return subprocess.CompletedProcess(args, 1 if fails == "exit" else 0, "not json" if fails == "json" else "{}", "")

    monkeypatch.setattr(ci_scope.subprocess, "run", fake)
    assert push(repo) == ci_scope.ALL


def main_run(sha: str, number: int = 1, **over: object) -> dict[str, object]:
    return a_run(number, head_sha=sha, event="push", head_branch="main", display_title="x") | over


@pytest.mark.parametrize(
    ("before_runs", "jobs"),
    [
        ([{}], set()),
        ([{"event": "workflow_dispatch"}], set()),  # a full run by hand repaired main
        ([{"conclusion": "failure"}, {"event": "workflow_dispatch"}], set()),
        ([{"conclusion": "failure"}], set(ci_scope.JOBS)),  # failed, or never started (no minutes left)
        ([{"status": "in_progress", "conclusion": None}], set(ci_scope.JOBS)),
        ([{"event": "workflow_dispatch", "head_branch": "feat/x"}], set(ci_scope.JOBS)),
        ([{"event": "pull_request"}], set(ci_scope.JOBS)),
        ([], set(ci_scope.JOBS)),
    ],
)
def test_fewer_jobs_need_a_green_main_before(repo: Path, monkeypatch, before_runs, jobs: set[str]) -> None:
    """Else a broken job disappears behind the next unrelated merge."""
    head = branch_and_merge(repo, main_moves=False)
    before = run(repo, "rev-parse", "HEAD^1")
    runs = {head: [a_run(head_sha=head)], before: [main_run(before, i, **over) for i, over in enumerate(before_runs)]}
    real, asked = subprocess.run, []

    def fake(args, **kwargs):
        if args[0] != "gh":
            return real(args, **kwargs)
        asked.append(args[2])
        sha = re.search(r"head_sha=([0-9a-f]{40})", args[2])[1]
        return subprocess.CompletedProcess(args, 0, json.dumps({"workflow_runs": runs[sha]}), "")

    monkeypatch.setattr(ci_scope.subprocess, "run", fake)
    assert push(repo) == jobs
    assert asked and all(a.startswith("repos/o/r/actions/workflows/ci.yml/") for a in asked)


def test_main_writes_every_job(repo: Path, monkeypatch, tmp_path: Path) -> None:
    out = tmp_path / "out.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("EVENT_NAME", "pull_request")
    assert ci_scope.main() == 0
    assert out.read_text(encoding="utf-8").splitlines() == [f"{job}=true" for job in ci_scope.JOBS]
