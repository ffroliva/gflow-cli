"""What the unattended nightly canary may run is a fixed, reviewed list.

The canary selects ``-m "e2e_auth or canary"``. ``canary`` is put on a handful of $0 image
tests so the nightly exercises the headless reCAPTCHA mint, which ``e2e_auth`` never does.
Image generation costs no credits but draws on the account's daily image cap, so the list is
pinned here: growing it has to be a deliberate edit. Credit tiers are kept out by the runner
itself (``tier_expression``), so no tag combination can select a billed test.

The scan reads source, not a pytest collection: collecting the whole tree takes ~25 s.
"""

from __future__ import annotations

import ast
import importlib.util
import itertools
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_TESTS = _ROOT / "tests"

# The nightly image probe: one plain CLI text-to-image, one image-to-image from a local
# reference, one MCP generation. Three images a night, zero credits.
_EXPECTED = {
    "e2e/test_json_output_e2e.py::test_e2e_image_t2i_json_shape[t2i]",
    "e2e/test_json_output_e2e.py::test_e2e_image_gen_with_a_local_ref_resolves_to_i2i",
    "e2e/test_out_file_mcp_e2e.py::test_mcp_generate_image_writes_to_out_file",
}


def _mark_names(node: ast.AST | None) -> set[str]:
    """Marker names under ``node``: ``pytest.mark.X`` and ``mark.X``."""
    names: set[str] = set()
    for sub in ast.walk(node) if node is not None else ():
        if isinstance(sub, ast.Attribute) and (
            (isinstance(sub.value, ast.Attribute) and sub.value.attr == "mark")
            or (isinstance(sub.value, ast.Name) and sub.value.id == "mark")
        ):
            names.add(sub.attr)
    return names


def _pytestmark(body: list[ast.stmt]) -> set[str]:
    marks: set[str] = set()
    for stmt in body:
        if isinstance(stmt, ast.Assign):
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, ast.AnnAssign):
            targets, value = [stmt.target], stmt.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets):
            marks |= _mark_names(value)
    return marks


def _param_cases(call: ast.Call) -> list[tuple[str, set[str]]]:
    """(id, marks) per case of one ``parametrize``; a ``pytest.param`` carries its own marks."""
    kwargs = {k.arg: k.value for k in call.keywords}
    values = call.args[1] if len(call.args) > 1 else kwargs.get("argvalues")
    if not isinstance(values, ast.List | ast.Tuple):
        # Computed values: ids unknown, so any mark inside lands on an unexpected "?" case.
        return [("?", _mark_names(values))]
    cases: list[tuple[str, set[str]]] = []
    for index, value in enumerate(values.elts):
        marks: set[str] = set()
        label: ast.expr = value
        func = value.func if isinstance(value, ast.Call) else None
        if (
            isinstance(value, ast.Call)
            and getattr(func, "attr", getattr(func, "id", "")) == "param"
        ):
            kw = {k.arg: k.value for k in value.keywords}
            marks = _mark_names(kw.get("marks"))
            label = kw.get("id") or (value.args[0] if value.args else value)
        ident = label.value if isinstance(label, ast.Constant) else index
        cases.append((str(ident), marks))
    return cases


def _cases(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, set[str]]:
    common: set[str] = set()
    grids: list[list[tuple[str, set[str]]]] = []
    for dec in fn.decorator_list:
        if isinstance(dec, ast.Call) and "parametrize" in _mark_names(dec.func):
            grids.append(_param_cases(dec))
        else:
            common |= _mark_names(dec)
    if not grids:
        return {fn.name: common}
    out: dict[str, set[str]] = {}
    for combo in itertools.product(*grids):
        out[f"{fn.name}[{'-'.join(i for i, _ in combo)}]"] = common.union(*(m for _, m in combo))
    return out


def _tests_in(body: list[ast.stmt], inherited: set[str], prefix: str) -> dict[str, set[str]]:
    marks = inherited | _pytestmark(body)
    found: dict[str, set[str]] = {}
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
            "test"
        ):
            for name, own in _cases(node).items():
                found[f"{prefix}{name}"] = marks | own
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            class_marks = marks | set().union(*(_mark_names(d) for d in node.decorator_list))
            found |= _tests_in(node.body, class_marks, f"{prefix}{node.name}::")
    return found


def _canary_tests() -> dict[str, set[str]]:
    """Every test case under tests/ that carries ``canary``, mapped to all its marker names."""
    found: dict[str, set[str]] = {}
    for path in sorted(_TESTS.rglob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        if "canary" not in source:
            continue  # a marker is a literal name; this keeps the scan in milliseconds
        rel = path.relative_to(_TESTS).as_posix()
        for name, marks in _tests_in(ast.parse(source).body, set(), f"{rel}::").items():
            if "canary" in marks:
                found[name] = marks
    return found


def test_the_canary_runs_exactly_the_reviewed_image_probe() -> None:
    assert set(_canary_tests()) == _EXPECTED


def test_no_gherkin_scenario_is_tagged_canary() -> None:
    """pytest-bdd turns a scenario tag into a marker, out of reach of the scan above."""
    tagged = [
        p.relative_to(_TESTS).as_posix()
        for p in _TESTS.rglob("*.feature")
        if re.search(r"@canary\b", p.read_text(encoding="utf-8"))
    ]
    assert tagged == []


def test_the_scan_sees_parameter_cases_class_methods_and_bare_marks() -> None:
    source = (
        "import pytest\nfrom pytest import mark\n"
        "@pytest.mark.parametrize('v', [pytest.param('a', marks=pytest.mark.canary), 'b'])\n"
        "def test_p(v): ...\n"
        "@pytest.mark.parametrize('v', argvalues=[pytest.param('c', marks=[mark.canary])])\n"
        "def test_kw(v): ...\n"
        "class TestK:\n"
        "    @mark.canary\n"
        "    def test_m(self): ...\n"
    )
    found = _tests_in(ast.parse(source).body, set(), "")
    assert {n for n, m in found.items() if "canary" in m} == {
        "test_p[a]",
        "test_kw[c]",
        "TestK::test_m",
    }


def _runner() -> Any:
    spec = importlib.util.spec_from_file_location(
        "run_canary_selection_under_test", _ROOT / "scripts" / "canary" / "run_canary.py"
    )
    assert spec and spec.loader
    mod: Any = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_the_runner_deselects_every_credit_tier_whatever_the_markers_say() -> None:
    mod = _runner()

    expression = mod.tier_expression("e2e_auth or canary")

    # Parenthesized: unwrapped, `e2e_auth or canary and not X` would leave e2e_auth unguarded.
    assert expression.startswith("(e2e_auth or canary) and not (")
    assert set(mod._NEVER_SELECTED) == set(mod._MANUAL_ONLY_MARKERS) - {"e2e_image"}
    assert "e2e_video" in mod._NEVER_SELECTED


def test_a_tier_run_clears_last_nights_junit_and_cannot_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _runner()
    junit = tmp_path / "canary-junit.xml"
    junit.write_text("<testsuites/>", encoding="utf-8")
    monkeypatch.setattr(mod, "JUNIT_PATH", junit)
    monkeypatch.setenv("GFLOW_CLI_E2E_RUN_VIDEO", "1")
    seen: dict[str, Any] = {}

    def timed_out(cmd: list[str], *, env: dict[str, str], timeout: float) -> None:
        seen.update(cmd=cmd, env=env, junit_left=junit.exists())
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(mod, "_run", timed_out)

    rc, output, _ = mod.run_tiers("p", "e2e_auth or canary")

    assert rc == 1 and mod._TIMEOUT_MARK in output
    assert seen["junit_left"] is False  # a killed run reports no counts, not yesterday's
    cmd = seen["cmd"]
    marker_flag = len(cmd) - 1 - cmd[::-1].index("-m")  # the first -m is `python -m pytest`
    assert cmd[marker_flag + 1] == mod.tier_expression("e2e_auth or canary")
    assert "GFLOW_CLI_E2E_RUN_VIDEO" not in seen["env"]


def test_main_tier_never_receives_project_and_extra_run_is_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _runner()
    junit = tmp_path / "canary-junit.xml"
    monkeypatch.setattr(mod, "JUNIT_PATH", junit)
    seen: list[tuple[list[str], dict[str, str], float]] = []

    def completed(
        cmd: list[str], *, env: dict[str, str], timeout: float
    ) -> subprocess.CompletedProcess[str]:
        seen.append((cmd, env, timeout))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setenv("GFLOW_CLI_E2E_PROJECT", "inherited-project")
    monkeypatch.setattr(mod, "_run", completed)

    mod.run_tiers("p", "e2e_auth or canary", "explicit-project")
    mod.run_project_tests("p", "explicit-project")

    assert "GFLOW_CLI_E2E_PROJECT" not in seen[0][1]
    assert seen[0][2] == mod._TIER_TIMEOUT_S
    assert seen[1][1]["GFLOW_CLI_E2E_PROJECT"] == "explicit-project"
    assert seen[1][0][seen[1][0].index("--junitxml") + 1] == str(mod.PROJECT_JUNIT_PATH)
    assert seen[1][2] == mod._PROJECT_TIMEOUT_S
    assert "tests/e2e/test_data_sync_captions_e2e.py" in seen[1][0]
    assert seen[1][0][seen[1][0].index("-m", seen[1][0].index("pytest")) + 1] == "e2e"


def test_project_run_failure_makes_the_canary_red_and_merges_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _runner()
    main_junit = tmp_path / "main.xml"
    project_junit = tmp_path / "project.xml"
    monkeypatch.setattr(mod, "JUNIT_PATH", main_junit)
    monkeypatch.setattr(mod, "PROJECT_JUNIT_PATH", project_junit)
    monkeypatch.setattr(mod, "probe_auth", lambda _profile: True)
    monkeypatch.setattr(mod, "run_tiers", lambda *_args: (0, "", 2.0))
    monkeypatch.setattr(mod, "run_project_tests", lambda *_args: (1, "E   AssertionError", 3.0))
    parsed = iter(
        [
            (1, 0, 2, (), ()),
            (0, 1, 0, ("tests.e2e.test_sync::test_captions",), ()),
        ]
    )
    monkeypatch.setattr(mod, "parse_junit", lambda _path: next(parsed))
    monkeypatch.setattr(mod, "rpc_drift_section", lambda **_kwargs: "")
    monkeypatch.setattr(mod, "model_drift_section", lambda _profile: "")
    monkeypatch.setattr(mod, "continuity", lambda *_args: ({}, ""))
    reports: list[str] = []
    monkeypatch.setattr(mod, "publish", lambda _issue, _state, body, *_args: reports.append(body))
    monkeypatch.setattr(
        "sys.argv", ["run_canary.py", "--profile", "p", "--project", "project", "--dry-run"]
    )

    assert mod.main() == 0
    assert "### RED" in reports[0]
    assert "| passed | 1 |" in reports[0]
    assert "| failed | 1 |" in reports[0]
    assert "test_captions" in reports[0]
    assert "**Project run:** failed" in reports[0]


def test_project_run_replaces_main_tier_missing_project_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _runner()
    main_junit = tmp_path / "main.xml"
    project_junit = tmp_path / "project.xml"
    monkeypatch.setattr(mod, "JUNIT_PATH", main_junit)
    monkeypatch.setattr(mod, "PROJECT_JUNIT_PATH", project_junit)
    monkeypatch.setattr(mod, "probe_auth", lambda _profile: True)
    monkeypatch.setattr(mod, "run_tiers", lambda *_args: (0, "", 2.0))
    monkeypatch.setattr(mod, "run_project_tests", lambda *_args: (0, "", 3.0))
    main_junit.write_text(
        '<testsuites><testsuite tests="1" skipped="1"><testcase '
        'classname="tests.e2e.test_data_sync_captions_e2e" name="test_captions">'
        '<skipped message="GFLOW_CLI_E2E_PROJECT is not set"/></testcase>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    project_junit.write_text(
        '<testsuites><testsuite tests="1"><testcase '
        'classname="tests.e2e.test_data_sync_captions_e2e" name="test_captions"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "rpc_drift_section", lambda **_kwargs: "")
    monkeypatch.setattr(mod, "model_drift_section", lambda _profile: "")
    monkeypatch.setattr(mod, "continuity", lambda *_args: ({}, ""))
    reports: list[str] = []
    monkeypatch.setattr(mod, "publish", lambda _issue, _state, body, *_args: reports.append(body))
    monkeypatch.setattr(
        "sys.argv", ["run_canary.py", "--profile", "p", "--project", "project", "--dry-run"]
    )

    assert mod.main() == 0
    assert "| passed | 1 |" in reports[0]
    assert "| skipped | 0 |" in reports[0]
    assert "**Skipped (no `GFLOW_CLI_E2E_PROJECT`" not in reports[0]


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
    # Installing Chromium, both tiers, then five minutes for the drift read and publishing.
    caps = mod._BROWSER_INSTALL_TIMEOUT_S + mod._TIER_TIMEOUT_S + mod._PROJECT_TIMEOUT_S
    assert task_limit_s - caps >= 5 * 60


def test_a_timed_out_tier_says_so_instead_of_reporting_zero_failures() -> None:
    mod = _runner()
    output = "E   CanaryTimeout: tier exceeded the wall-clock cap"

    note = mod.run_note(mod.RED, 1, output)

    assert "cap" in note and "no test result" in note
    assert "every selected test skipped" in mod.run_note(mod.DEFERRED, 0, "")
    assert mod.run_note(mod.RED, 1, "E   AssertionError") == ""


def test_the_scheduled_task_runs_the_runners_default_markers() -> None:
    mod = _runner()
    register = (_ROOT / "scripts" / "canary" / "register_task.ps1").read_text(encoding="utf-8")

    assert f"[string]$Markers = '{mod.DEFAULT_MARKERS}'" in register
