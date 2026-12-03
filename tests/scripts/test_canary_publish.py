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


def test_canary_history_lives_outside_the_checkout(canary: Any) -> None:
    """The remedy for a broken canary clone is a re-clone; it must not take the history.

    Re-cloning on 2026-12-03 lost ``tmp/rpc-inventory`` (the #1223 per-build archive), the
    RED logs and the streak state, because all three lived inside the checkout.
    """
    from scripts.canary import rpc_drift

    for path in (canary.STATE_PATH, canary.CANARY_HOME, rpc_drift.ARCHIVE_DIR):
        assert not path.is_relative_to(canary.REPO_ROOT), path


def test_red_evidence_is_kept_in_the_canary_home(
    canary: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    junit = tmp_path / "checkout" / "canary-junit.xml"
    junit.parent.mkdir()
    junit.write_text("<testsuites/>", encoding="utf-8")
    home = tmp_path / "home"
    monkeypatch.setattr(canary, "JUNIT_PATH", junit)
    monkeypatch.setattr(canary, "CANARY_HOME", home)

    kept = canary.preserve_evidence("2026-12-03 02:00 UTC")

    assert kept is not None and kept.parent == home
    assert kept.read_text(encoding="utf-8") == "<testsuites/>"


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
