"""A canary whose checkout is broken must still say so on the issue.

From 2026-11-25 the canary clone had no ``.git``. Every night ``git status`` failed
with empty stdout, which read as "clean"; the fetch then failed, the run became
DEFERRED, and ``gh issue edit`` -- resolving the repository from the missing
checkout -- failed too. The process exited 1 and published nothing, so the issue
showed a week-old RED that read like a machine that was switched off.
"""

from __future__ import annotations

import importlib.util
import os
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
    ceiling = os.environ.get("GIT_CEILING_DIRECTORIES", "")
    monkeypatch.setenv(
        "GIT_CEILING_DIRECTORIES", os.pathsep.join(filter(None, [str(tmp_path), ceiling]))
    )
    real_run = canary._run
    others: list[list[str]] = []

    def status_only(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["git", "status"]:
            return real_run(cmd, **kw)
        # Never let a fetch or a forced checkout reach whatever git finds.
        others.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, "", "")

    monkeypatch.setattr(canary, "_run", status_only)

    reason = canary.sync_to_develop()

    assert reason is not None
    assert "not a git checkout" in reason
    assert others == []


def test_canary_history_lives_outside_the_checkout(canary: Any) -> None:
    """The remedy for a broken canary clone is a re-clone; it must not take the history.

    Re-cloning on 2026-12-03 lost ``tmp/rpc-inventory`` (the #1223 per-build archive), the
    RED logs and the streak state, because all three lived inside the checkout.
    """
    from scripts.canary import rpc_drift

    for path in (canary.STATE_PATH, canary.CANARY_HOME, rpc_drift.ARCHIVE_DIR):
        assert not path.is_relative_to(canary.REPO_ROOT), path
    # rpc_drift runs standalone, so it spells the home itself; keep the two in step.
    assert rpc_drift.ARCHIVE_DIR.parent == canary.CANARY_HOME


def test_an_unwritable_canary_home_does_not_stop_the_publish(
    canary: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    junit = tmp_path / "canary-junit.xml"
    junit.write_text("<testsuites/>", encoding="utf-8")
    home = tmp_path / "home"
    home.write_text("a file where the folder should be", encoding="utf-8")
    monkeypatch.setattr(canary, "JUNIT_PATH", junit)
    monkeypatch.setattr(canary, "CANARY_HOME", home)

    assert canary.preserve_evidence("2026-12-03 02:00 UTC") is None


def test_a_dry_run_leaves_the_shared_history_alone(
    canary: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """CANARY_HOME is shared by every checkout; a developer's dry run must not reset the nightly."""
    writes: list[str] = []
    junit = tmp_path / "canary-junit.xml"
    junit.write_text(
        '<testsuites><testsuite tests="1" failures="1" errors="0" skipped="0">'
        '<testcase classname="t" name="test_x"><failure>E   AssertionError</failure>'
        "</testcase></testsuite></testsuites>",
        encoding="utf-8",
    )
    monkeypatch.setattr(canary, "JUNIT_PATH", junit)
    monkeypatch.setattr(canary, "probe_auth", lambda profile: True)
    monkeypatch.setattr(canary, "run_tiers", lambda *a: (1, "E   AssertionError", 1.0))
    monkeypatch.setattr(canary, "rpc_drift_section", lambda write: "")
    monkeypatch.setattr(canary, "model_drift_section", lambda profile: "")
    monkeypatch.setattr(canary, "save_state", lambda *a, **k: writes.append("state"))
    monkeypatch.setattr(canary, "preserve_evidence", lambda *a: writes.append("evidence"))
    monkeypatch.setattr("sys.argv", ["run_canary.py", "--profile", "x", "--dry-run"])

    assert canary.main() == 0
    assert "[RED]" in capsys.readouterr().out
    assert writes == []


def test_a_crashed_tier_leaves_the_streak_alone(
    canary: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A crash records no test, so it says nothing about Flow; it must not reset the streak.

    On 2026-12-07 pytest died with 0xC0000005 and the run wrote an empty fingerprint over the
    previous night's, so the next red could no longer say whether its failing set changed.
    """
    writes: list[object] = []
    monkeypatch.setattr(canary, "probe_auth", lambda profile: True)
    monkeypatch.setattr(canary, "run_tiers", lambda *a: (0xC0000005, "Windows fatal", 1.0))
    monkeypatch.setattr(canary, "JUNIT_PATH", tmp_path / "absent.xml")  # a crash writes none
    monkeypatch.setattr(canary, "rpc_drift_section", lambda write: "")
    monkeypatch.setattr(canary, "model_drift_section", lambda profile: "")
    monkeypatch.setattr(canary, "preserve_evidence", lambda *a: None)
    monkeypatch.setattr(canary, "load_state", lambda: {"fingerprint": "abc", "runs": 3})
    monkeypatch.setattr(canary, "save_state", lambda state: writes.append(state))
    monkeypatch.setattr(canary, "publish", lambda *a: writes.append(a[1]))
    monkeypatch.setattr("sys.argv", ["run_canary.py", "--profile", "x", "--issue", "559"])

    assert canary.main() == 0
    assert writes == ["RED"]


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
