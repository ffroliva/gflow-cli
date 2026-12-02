"""Every shipped ``GFlowError`` subclass, whichever test modules ran first (#1663, #1715)."""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import gflow_cli.errors as errors_module
from gflow_cli.errors import GFlowError

_SRC = Path(__file__).resolve().parents[1] / "src" / "gflow_cli"
_ERRORS_PKG = _SRC / "_errors"


def import_error_modules() -> None:
    """Import every module that subclasses a class from :mod:`gflow_cli.errors`."""
    names = {
        n
        for n, v in vars(errors_module).items()
        if isinstance(v, type) and issubclass(v, GFlowError)
    }
    assert names, "no error classes found: the walk below would check nothing"
    base = re.compile(r"^class \w+\((?:\w+\.)?(\w+)\)", re.M)
    for path in _SRC.rglob("*.py"):
        if path.name == "errors.py" or _ERRORS_PKG in path.parents:
            continue
        if names & set(base.findall(path.read_text("utf-8"))):
            parts = path.relative_to(_SRC).with_suffix("").parts
            importlib.import_module(".".join(("gflow_cli", *parts)).removesuffix(".__init__"))


def all_error_classes() -> list[type[GFlowError]]:
    import_error_modules()
    seen: list[type[GFlowError]] = []
    stack: list[type[GFlowError]] = [GFlowError]
    while stack:
        cls = stack.pop()
        if cls not in seen:
            seen.append(cls)
            stack.extend(cls.__subclasses__())
    # Shipped classes only: other test modules define throwaway subclasses.
    return [c for c in seen if c.__module__.startswith("gflow_cli")]
