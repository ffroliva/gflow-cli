"""A paid e2e run (``GFLOW_CLI_E2E_RUN_VIDEO=1``) must not skip for a missing fixture env.

A skip exits 0, so a paid run that never reached its test reads as a pass.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.e2e.conftest import missing_fixture

_E2E = Path(__file__).parent / "e2e"


@pytest.mark.parametrize(
    ("run_video", "outcome"),
    [("1", pytest.fail.Exception), ("", pytest.skip.Exception)],
)
def test_missing_fixture_fails_only_a_paid_run(
    monkeypatch: pytest.MonkeyPatch, run_video: str, outcome: type[BaseException]
) -> None:
    monkeypatch.setenv("GFLOW_CLI_E2E_RUN_VIDEO", run_video)
    with pytest.raises(outcome, match="GFLOW_CLI_E2E_PROJECT"):
        missing_fixture("set GFLOW_CLI_E2E_PROJECT")


def _env_names(fn: ast.AST) -> set[str]:
    """Names assigned from the environment inside *fn*."""
    return {
        target.id
        for node in ast.walk(fn)
        if isinstance(node, ast.Assign) and "os.environ" in ast.unparse(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def _skips_on_missing_env(path: Path) -> list[int]:
    found: list[int] = []
    for fn in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        names = _env_names(fn)
        for node in ast.walk(fn):
            if not isinstance(node, ast.If) or "pytest.skip(" not in ast.unparse(node.body[0]):
                continue
            missing = {
                n.operand.id
                for n in ast.walk(node.test)
                if isinstance(n, ast.UnaryOp)
                and isinstance(n.op, ast.Not)
                and isinstance(n.operand, ast.Name)
            }
            if missing & names:
                found.append(node.lineno)
    return found


def test_no_paid_e2e_module_skips_on_a_missing_fixture_env() -> None:
    modules = [_E2E / "conftest.py"] + [
        p
        for p in sorted(_E2E.glob("test_*.py"))
        if "GFLOW_CLI_E2E_RUN_VIDEO" in p.read_text(encoding="utf-8")
    ]
    offenders = [f"{p.name}:{line}" for p in modules for line in _skips_on_missing_env(p)]
    # video_edit and others take their fixtures from the extend module's ``_env``.
    assert not offenders, "use conftest.missing_fixture instead: " + ", ".join(offenders)
