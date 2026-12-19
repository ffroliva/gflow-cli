"""No e2e module imports an extra-only package at module level (#559).

pytest imports every collected module before it applies ``-m`` deselection, so a
module-level ``from pptx import ...`` in ``tests/e2e/`` breaks collection of the whole
run (``pytest -m "e2e_auth or canary"`` included) in an environment created by a plain
``uv sync``, which installs ``[dependency-groups].dev`` and no optional extra. The
nightly canary failed that way for four nights. An e2e that needs such a package
imports it inside the function that uses it, so the test still fails loudly when it
is selected and the package is missing.

The extra-only distributions are derived from ``pyproject.toml``: every entry of
``[project.optional-dependencies]`` that neither ``[project].dependencies`` nor
``[dependency-groups].dev`` declares. A distribution name does not always match its
import name, so ``_IMPORT_NAMES`` maps them; a guard fails when an extra adds a
distribution the map does not cover.

Lives in ``tests/`` because everything under ``tests/e2e/`` is deselected by default.
"""

from __future__ import annotations

import ast
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_E2E = _ROOT / "tests" / "e2e"

# Extra-only distribution -> the top-level module it provides. ``None`` marks a
# distribution that a plain ``uv sync`` still installs transitively.
_IMPORT_NAMES: dict[str, str | None] = {
    "python-pptx": "pptx",
    "gcsfs": "gcsfs",
    "s3fs": "s3fs",
    "universal-pathlib": "upath",
    "edge-tts": "edge_tts",
    "patchright": "patchright",
    "pytest": None,  # required by the dev group's pytest-asyncio, pytest-bdd and pytest-cov
}


def _dist_name(requirement: str) -> str:
    return re.split(r"[<>=!~;\[ ]", requirement, maxsplit=1)[0].strip().lower().replace("_", "-")


def _extra_only_distributions() -> set[str]:
    data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    base = {_dist_name(r) for r in data["project"]["dependencies"]}
    base |= {_dist_name(r) for r in data["dependency-groups"]["dev"] if isinstance(r, str)}
    extras = data["project"]["optional-dependencies"].values()
    return {_dist_name(r) for reqs in extras for r in reqs} - base


def _is_type_checking(node: ast.If) -> bool:
    test = node.test
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute)
        and test.attr == "TYPE_CHECKING"
        and isinstance(test.value, ast.Name)
        and test.value.id == "typing"
    )


def _import_time_imports(body: list[ast.stmt]) -> Iterator[tuple[int, str]]:
    """Top-level module names imported while the module itself is imported."""
    for node in body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                yield node.lineno, node.module.split(".")[0]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        elif isinstance(node, ast.If) and _is_type_checking(node):
            yield from _import_time_imports(node.orelse)
        else:
            # An except handler and a match case are not statements; each holds a body.
            for field in ("body", "orelse", "finalbody", "handlers", "cases"):
                for child in getattr(node, field, None) or []:
                    stmts = [child] if isinstance(child, ast.stmt) else child.body
                    yield from _import_time_imports(stmts)


@pytest.mark.parametrize(
    "source",
    [
        "match 1:\n    case 1:\n        import pptx\n",
        "if config.TYPE_CHECKING:\n    import pptx\n",
    ],
    ids=["match-case", "not-the-typing-guard"],
)
def test_the_scan_reaches_every_import_time_branch(source: str) -> None:
    assert [name for _, name in _import_time_imports(ast.parse(source).body)] == ["pptx"]


def test_every_extra_only_distribution_has_an_import_name() -> None:
    unmapped = sorted(_extra_only_distributions() - _IMPORT_NAMES.keys())
    assert not unmapped, f"add these extra-only distributions to _IMPORT_NAMES: {unmapped}"


def test_no_e2e_module_imports_an_extra_only_package_at_module_level() -> None:
    forbidden = {
        name
        for dist in _extra_only_distributions()
        if (name := _IMPORT_NAMES.get(dist)) is not None
    }
    assert "pptx" in forbidden
    offenders = [
        f"{path.relative_to(_ROOT).as_posix()}:{lineno} imports {module}"
        for path in sorted(_E2E.rglob("*.py"))
        for lineno, module in _import_time_imports(ast.parse(path.read_text(encoding="utf-8")).body)
        if module in forbidden
    ]
    assert not offenders, (
        "an extra-only package imported at module level breaks collection without the "
        "extra; import it inside the function that uses it:\n" + "\n".join(offenders)
    )
