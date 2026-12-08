"""`/gflow:status` finds plans in the untracked .local/plans/ folder (decision of 2026-12-07)."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

# scripts/ is not an importable package (see test_analyze_agent_ui_capture.py); load by path.
_MOD_PATH = Path(__file__).resolve().parents[2] / "scripts" / "dev" / "active_plan.py"
_spec = importlib.util.spec_from_file_location("active_plan", _MOD_PATH)
assert _spec is not None and _spec.loader is not None
active_plan = importlib.util.module_from_spec(_spec)
sys.modules["active_plan"] = active_plan
_spec.loader.exec_module(active_plan)


def test_local_plan_is_found_and_summarised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = tmp_path / "2026-12-07-upload-consent" / "PLAN.md"
    plan.parent.mkdir()
    plan.write_text("# Upload consent\n\n### Task 1\n- [ ] write the test\n", encoding="utf-8")
    # A local plan sits in the main checkout, outside this worktree's ROOT.
    monkeypatch.setattr(active_plan, "PLAN_DIRS", (tmp_path,))

    found = active_plan._find_plan("upload-consent")

    assert found == plan
    summary = active_plan._summarise_superpowers(found)
    assert "Progress: 0/1" in summary
    assert "write the test" in summary


def test_local_plan_wins_over_a_newer_tracked_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    local, tracked = tmp_path / "local", tmp_path / "tracked"
    plans = []
    for root in (local, tracked):
        plan = root / "2026-12-07-upload-consent" / "PLAN.md"
        plan.parent.mkdir(parents=True)
        plan.write_text("# p\n", encoding="utf-8")
        plans.append(plan)
    os.utime(plans[0], (100, 100))  # the local plan is older
    os.utime(plans[1], (200, 200))
    monkeypatch.setattr(active_plan, "PLAN_DIRS", (local, tracked))

    assert active_plan._find_plan("upload-consent") == plans[0]


def test_local_plans_of_the_main_checkout_come_first() -> None:
    # Every worktree of a clone shares the main checkout's .local/, found via the common git dir.
    common = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
        cwd=_MOD_PATH.parent,
    ).stdout.strip()
    main_checkout_plans = Path(common).parent / ".local" / "plans"

    assert active_plan.PLAN_DIRS == (main_checkout_plans, active_plan.SUPERPOWERS_DIR)
