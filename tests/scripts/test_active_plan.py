"""`/gflow:status` finds plans in the untracked .local/plans/ folder (decision of 2026-12-07)."""

import importlib.util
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


def test_local_plans_resolve_to_the_main_checkout() -> None:
    # Worktrees share the main checkout's .local/, so the path must not depend on the worktree.
    local = active_plan.PLAN_DIRS[0]
    assert local.parts[-2:] == (".local", "plans")
    assert ".claude" not in local.parts
