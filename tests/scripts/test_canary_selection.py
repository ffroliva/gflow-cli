"""What the unattended nightly canary may run is a fixed, reviewed list.

The canary selects ``-m "e2e_auth or canary"``. ``canary`` is put on a handful of $0 image
tests so the nightly exercises the headless reCAPTCHA mint, which ``e2e_auth`` never does.
Image generation costs no credits but draws on the account's daily image cap, so the list is
pinned here: growing it, or tagging anything that spends credits, has to be a deliberate edit.
"""

from __future__ import annotations

import ast
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
_E2E = _ROOT / "tests" / "e2e"

# The nightly image probe: one plain CLI text-to-image, one image-to-image from a local
# reference, one MCP generation. Three images a night, zero credits.
_EXPECTED = {
    "test_json_output_e2e.py::test_e2e_image_t2i_json_shape",
    "test_json_output_e2e.py::test_e2e_image_gen_with_a_local_ref_resolves_to_i2i",
    "test_out_file_mcp_e2e.py::test_mcp_generate_image_writes_to_out_file",
}
_NEVER_UNATTENDED = {"e2e_video", "e2e_batch", "e2e_character", "smoke"}


def _mark_names(nodes: list[ast.expr]) -> set[str]:
    """Marker names in decorators, ``pytestmark`` values and ``pytest.param(marks=...)``."""
    names: set[str] = set()
    for node in nodes:
        for sub in ast.walk(node):
            if (
                isinstance(sub, ast.Attribute)
                and isinstance(sub.value, ast.Attribute)
                and sub.value.attr == "mark"
            ):
                names.add(sub.attr)
    return names


def _canary_tests() -> dict[str, set[str]]:
    """Every test carrying ``canary`` anywhere, mapped to all its marker names."""
    found: dict[str, set[str]] = {}
    for path in sorted(_E2E.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        module_marks = _mark_names(
            [
                stmt.value
                for stmt in tree.body
                if isinstance(stmt, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in stmt.targets)
            ]
        )
        for fn in tree.body:
            if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and fn.name.startswith(
                "test_"
            ):
                marks = module_marks | _mark_names(list(fn.decorator_list))
                if "canary" in marks:
                    found[f"{path.name}::{fn.name}"] = marks
    return found


def test_the_canary_runs_exactly_the_reviewed_image_probe() -> None:
    assert set(_canary_tests()) == _EXPECTED


def test_nothing_the_canary_runs_spends_credits_or_drives_a_batch() -> None:
    for name, marks in _canary_tests().items():
        assert not marks & _NEVER_UNATTENDED, f"{name} carries {marks & _NEVER_UNATTENDED}"


def _runner() -> Any:
    spec = importlib.util.spec_from_file_location(
        "run_canary_selection_under_test", _ROOT / "scripts" / "canary" / "run_canary.py"
    )
    assert spec and spec.loader
    mod: Any = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_tier_cap_leaves_room_to_publish_before_the_task_limit() -> None:
    """Task Scheduler kills the process at its limit, before it can publish.

    The tier cap must end the run early enough for the auth re-probe, the RPC and model
    sections and the publish (a few minutes) to fit under the task limit. On 2026-12-03 the
    205-test tier ran past the old 45-minute cap while still moving.
    """
    mod = _runner()
    register = (_ROOT / "scripts" / "canary" / "register_task.ps1").read_text(encoding="utf-8")
    match = re.search(r"-ExecutionTimeLimit \(New-TimeSpan -Hours (\d+)\)", register)
    assert match
    task_limit_s = int(match.group(1)) * 3600

    assert mod._TIER_TIMEOUT_S >= 90 * 60
    assert task_limit_s - mod._TIER_TIMEOUT_S >= 15 * 60


def test_a_timed_out_tier_says_so_instead_of_reporting_zero_failures() -> None:
    mod = _runner()
    output = "E   CanaryTimeout: tier exceeded the wall-clock cap"

    note = mod.run_note(mod.RED, 1, output)

    assert "cap" in note and "no test result" in note
    assert "every selected test skipped" in mod.run_note(mod.DEFERRED, 0, "")
    assert mod.run_note(mod.RED, 1, "E   AssertionError") == ""


def test_the_runner_selects_the_canary_marker_by_default() -> None:
    mod = _runner()

    assert mod.DEFAULT_MARKERS == "e2e_auth or canary"
    register = (_ROOT / "scripts" / "canary" / "register_task.ps1").read_text(encoding="utf-8")
    assert "[string]$Markers = 'e2e_auth or canary'" in register
