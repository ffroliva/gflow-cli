"""A canary whose checkout is broken must still say so on the issue.

From 2026-11-25 the canary clone had no ``.git``. Every night ``git status`` failed
with empty stdout, which read as "clean"; the fetch then failed, the run became
DEFERRED, and ``gh issue edit`` -- resolving the repository from the missing
checkout -- failed too. The process exited 1 and published nothing, so the issue
showed a week-old RED that read like a machine that was switched off.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_RUNNER = Path(__file__).resolve().parents[2] / "scripts" / "canary" / "run_canary.py"


@pytest.fixture
def canary() -> Any:
    spec = importlib.util.spec_from_file_location("run_canary_publish_under_test", _RUNNER)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_sync_refuses_a_directory_that_is_not_a_git_checkout(
    canary: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    not_a_repo = tmp_path / "canary"
    not_a_repo.mkdir()
    monkeypatch.setattr(canary, "REPO_ROOT", not_a_repo)
    # Real git, stopped from finding a repository above the test directory.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))

    reason = canary.sync_to_develop()

    assert reason is not None
    assert "not a git checkout" in reason


def test_publish_names_the_repository_so_it_works_outside_a_checkout(
    canary: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(canary, "_run", fake_run)

    canary.publish(559, "DEFERRED", "body", "2026-12-03 02:00 UTC", dry_run=False)

    gh_calls = [c for c in calls if c[0] == "gh"]
    assert len(gh_calls) == 2
    for cmd in gh_calls:
        assert cmd[cmd.index("--repo") + 1] == "ffroliva/gflow-cli"
