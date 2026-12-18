"""Import boundaries of the SVG to PowerPoint converter (``services/svg_pptx``).

The domain modules turn an SVG into a neutral slide model and know nothing about python-pptx
or the adapters; the two ports (``ImageSource``, ``DeckWriter``) are the only boundaries; the
adapters are assembled in ``wiring`` and nowhere else.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "gflow_cli"
PACKAGE = SRC / "services" / "svg_pptx"
ROOT = "gflow_cli.services.svg_pptx"
ADAPTERS = f"{ROOT}.adapters"


def _absolute(node: ast.ImportFrom, package: str) -> str:
    """The dotted module a ``from`` import names, with ``.`` and ``..`` resolved."""
    if not node.level:
        return node.module or ""
    parts = package.split(".")
    return ".".join(
        [*parts[: len(parts) - (node.level - 1)], *([node.module] if node.module else [])]
    )


def _imports(path: Path, package: str = "") -> set[str]:
    """Every module a file imports, at any depth (function-level imports included).

    ``package`` is the file's own dotted package, to resolve relative imports against.
    """
    package = package or ".".join(path.relative_to(SRC.parent).parent.parts)
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = _absolute(node, package)
            found.add(module)
            found.update(f"{module}.{a.name}" for a in node.names)
    return found


def test_relative_imports_are_resolved_to_absolute_modules(tmp_path: Path) -> None:
    sibling = tmp_path / "domain_module.py"
    sibling.write_text(
        "from .adapters import pptx_writer\nfrom . import adapters\nfrom .. import svg_path\n",
        encoding="utf-8",
    )

    found = _imports(sibling, ROOT)

    assert f"{ROOT}.adapters.pptx_writer" in found
    assert ADAPTERS in found
    assert "gflow_cli.services.svg_path" in found


def _importers(needle: str, matches: Callable[[str], bool]) -> list[str]:
    """Source files (relative to ``SRC``) importing a module that ``matches``.

    Only files whose text mentions ``needle`` are parsed: the scan covers all of ``src``.
    """
    return sorted(
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if needle in p.read_text(encoding="utf-8")
        and not p.is_relative_to(PACKAGE / "adapters")
        and any(matches(m) for m in _imports(p))
    )


def _is_pptx(module: str) -> bool:
    return module == "pptx" or module.startswith("pptx.")


def _is_adapter(module: str) -> bool:
    return module == ADAPTERS or module.startswith(f"{ADAPTERS}.")


def _domain_modules() -> list[Path]:
    outside = {PACKAGE / "wiring.py", PACKAGE / "__init__.py"}
    return sorted(p for p in PACKAGE.glob("*.py") if p not in outside)


def test_the_package_has_domain_modules_to_check() -> None:
    names = {p.stem for p in _domain_modules()}
    assert {"parse", "style", "geometry", "builder", "text", "model", "convert"} <= names


def test_domain_modules_import_neither_python_pptx_nor_adapters() -> None:
    offences = [
        f"{p.name} imports {m}"
        for p in _domain_modules()
        for m in sorted(_imports(p))
        if _is_pptx(m) or _is_adapter(m)
    ]
    assert offences == []


def test_only_the_deck_writer_adapter_imports_python_pptx() -> None:
    writer = PACKAGE / "adapters" / "pptx_writer.py"
    assert any(_is_pptx(m) for m in _imports(writer))
    assert _importers("pptx", _is_pptx) == []
    others = [p.name for p in (PACKAGE / "adapters").glob("*.py") if p != writer]
    assert [n for n in others if any(_is_pptx(m) for m in _imports(PACKAGE / "adapters" / n))] == []


def test_adapters_are_imported_only_by_wiring() -> None:
    assert _importers("svg_pptx", _is_adapter) == ["services/svg_pptx/wiring.py"]


def test_adapters_do_not_reach_into_the_use_case_or_builders() -> None:
    allowed = {f"{ROOT}.model", f"{ROOT}.limits"}
    offences = [
        f"{p.name} imports {m}"
        for p in sorted((PACKAGE / "adapters").glob("*.py"))
        for m in sorted(_imports(p))
        if m.startswith(f"{ROOT}.") and not any(m == a or m.startswith(f"{a}.") for a in allowed)
    ]
    assert offences == []


def test_the_ports_module_declares_exactly_two_protocols() -> None:
    tree = ast.parse((PACKAGE / "ports.py").read_text(encoding="utf-8"))
    protocols = [
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and any(getattr(base, "id", "") == "Protocol" for base in node.bases)
    ]
    assert protocols == ["ImageSource", "DeckWriter"]
