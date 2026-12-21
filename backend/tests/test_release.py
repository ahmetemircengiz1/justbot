# covers: OPS-020, OPS-021, OPS-022, OPS-023
"""The release pipeline: only a version tag runs it, the full suite gates the images, images are
scanned and published by digest, production is a manual step, and the server's deploy script
takes nothing but four digest-pinned image lines."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = yaml.safe_load((WORKFLOWS / "release.yml").read_text(encoding="utf-8"))
PROMOTE = yaml.safe_load((WORKFLOWS / "release-promote.yml").read_text(encoding="utf-8"))
CI = yaml.safe_load((WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))
DEPLOY = ROOT / "deploy" / "release" / "deploy.sh"
DIGEST = "sha256:" + "a" * 64
GOOD = "".join(
    f"JUSTBOT_{name}_IMAGE=ghcr.io/owner/justbot-{name.lower()}@{DIGEST}\n" for name in ("BACKEND", "PARSER", "RERANKER", "POSTGRES")
)


def _on(workflow: dict) -> dict:
    return workflow.get("on") or workflow.get(True)  # YAML 1.1 reads `on` as True


def test_only_a_version_tag_runs_the_release() -> None:
    assert _on(RELEASE) == {"push": {"tags": ["v*"]}}
    assert "workflow_call" in _on(CI)
    assert set(_on(PROMOTE)) == {"workflow_dispatch"}


def test_no_image_is_built_before_the_full_suite_is_green() -> None:
    jobs = RELEASE["jobs"]
    assert jobs["suite"]["uses"] == "./.github/workflows/ci.yml"
    assert "suite" in jobs["images"]["needs"]
    assert jobs["publish"]["needs"] == ["version", "images"]
    steps = " ".join(step.get("run", "") for step in jobs["images"]["steps"])
    assert steps.index("trivy") < steps.index("docker push")  # scanned before published
    assert "--exit-code 1 --severity HIGH,CRITICAL" in steps
    names = {entry["name"] for entry in jobs["images"]["strategy"]["matrix"]["include"]}
    assert names == {"backend", "parser", "reranker", "postgres"}


def test_write_permissions_stay_in_the_jobs_that_need_them() -> None:
    for workflow in (RELEASE, PROMOTE):
        assert workflow["permissions"] == {"contents": "read"}
    jobs = RELEASE["jobs"]
    assert jobs["images"]["permissions"] == {"contents": "read", "packages": "write"}
    assert jobs["publish"]["permissions"] == {"contents": "write"}
    for job in (*jobs.values(), *PROMOTE["jobs"].values()):
        assert "timeout-minutes" in job or "uses" in job


def test_a_tag_reaches_the_remote_command_only_as_a_version() -> None:
    for job in (RELEASE["jobs"]["staging"], PROMOTE["jobs"]["production"]):
        script = "\n".join(step.get("run", "") for step in job["steps"])
        assert script.index("grep -Eq '^v[0-9]+\\.[0-9]+\\.[0-9]+$'") < script.index("ssh -i")


def _deploy(tmp_path: Path, content: str) -> subprocess.CompletedProcess[str]:
    release = tmp_path / "release.env"
    release.write_bytes(content.encode())
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    (fake / "docker").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")  # never a real docker
    (fake / "docker").chmod(0o755)
    env = dict(os.environ, PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", JUSTBOT_RELEASES_DIR=str(tmp_path / "state"), JUSTBOT_FIRST_DEPLOY="1")
    return subprocess.run(  # noqa: S603 - our own script, a temporary file
        [shutil.which("sh") or "sh", str(DEPLOY), str(release)], capture_output=True, text=True, env=env, timeout=120, check=False
    )


needs_sh = pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="needs a POSIX shell")


@needs_sh
def test_the_deploy_script_takes_four_pinned_images(tmp_path: Path) -> None:
    good = _deploy(tmp_path, GOOD)
    assert "invalid_release_file" not in good.stdout and "deploy_unhealthy" in good.stdout
    for bad in (
        GOOD.replace(DIGEST, "latest"),
        GOOD + "EXTRA=1\n",
        GOOD.replace("JUSTBOT_POSTGRES", "JUSTBOT_BACKEND"),
        GOOD.replace("ghcr.io/owner", "ghcr.io/owner;rm -rf x"),
        GOOD.splitlines()[0] + "\n",
    ):
        assert "invalid_release_file" in _deploy(tmp_path, bad).stdout, bad


@needs_sh
@settings(max_examples=25, deadline=None)
@given(st.text(max_size=300))
def test_no_other_text_passes_as_a_release_file(tmp_path_factory, text: str) -> None:
    out = _deploy(tmp_path_factory.mktemp("r"), text).stdout
    assert "invalid_release_file" in out or text.replace("\r", "") == GOOD
