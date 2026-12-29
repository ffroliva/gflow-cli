"""Enforce the locale-invariant selector rule in AGENTS.md on transport source."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

TRANSPORTS = Path(__file__).parents[3] / "src/gflow_cli/api/transports"
# Re-recording an existing contract must not silently add more label selectors.
CONTRACTS = {"_ui_common.py": ("ui_transport", 72), "_video_common.py": ("video_mixin", 10)}
LABEL = re.compile(
    r"(?:^|>>\s*)text\s*=|\[\s*(?:aria-label|placeholder|title|alt)\s*[*^$~|]?="
    r"|(?:normalize-space\(\s*(?:\.|text\(\))?\s*\)|text\(\))\s*="
    r"|:(?:has-text|text-matches)\("
    # Material icons use their invariant ligatures as text.
    r"|:(?<!mat-icon:)(?<!google-symbols:)(?<!\bi:)text(?:-is)?\(",
    re.IGNORECASE,
)
# Avoid constructing a syntax tree for wire-only modules. Include escaped literals.
SOURCE_MARKER = re.compile(
    r"""get_by_|has_(?:not_)?text|['"]\s*text\s*=|\\[xNuU0-7]|""" + LABEL.pattern, re.IGNORECASE
)
# Each entry permits one use of a measured token or user input in a named function.
TOKEN_EXPRESSIONS = {
    "migrated_upscale.py:_settled_menu_item": ["menu_token_pattern(token)"],
    "migrated_upscale.py:offered_default_scale": ["menu_token_pattern(token)"],
    "_mc_common.py:_ligature": ["_exact(name)"],
    "_mc_common.py:_select_resolution": ["re.compile(re.escape(resolution))"],
    "_mc_settings_pane.py:_resolution_radio": [
        r're.compile(rf"^\s*{re.escape(token)}\s*$", re.IGNORECASE)',
    ],
    "_mc_settings_pane.py:_pin_r2v_duration": ["_duration(wanted)"],
    "_mc_settings_pane.py:_select": [
        '_duration(wanted) if axis == "duration" else '
        '(_count(wanted) if axis == "count" else _exact(wanted))',
    ],
    "_mc_upload_frame.py:_pick_frame_by_name": ["name"],
    "_ui_common.py:_count_tabs_locator": ["_COUNT_TAB_TEXT_RE"],
    "_ui_common.py:_count_tab_locator_for": ['re.compile(rf"^({count}x|x{count})$")'],
    "_ui_settings.py:_read_displayed_count": ["_COUNT_TAB_TEXT_RE"],
    "_ui_settings.py:_apply_aspect_ratio": ["""f'[role="tab"]:text-is("{tab_text}")'"""],
    "_video_references.py:_try_select_existing_by_filename": [
        "page.get_by_alt_text(filename, exact=True)"
    ],
    "_video_references.py:_remote_option_tile": ["pattern"],
    "_video_references.py:_attach_reference_audio": ["voice_id", "voice_id"],
    "_video_settings.py:_set_output_count": [
        '''f"[role='tab']:text-is('{label}')"''',
        '''f"[role='tab']:has-text('{label}')"''',
    ],
    "_video_settings.py:_select_video_duration": [
        '''f"[role='tab']:text-is('{seconds}s')"''',
        '''f"[role='tab']:has(:text-is('{seconds}s'))"''',
        '''f"{role}:text-matches({token})"''',
    ],
}


def _text_arguments(call: ast.Call) -> Iterator[ast.expr]:
    if not isinstance(call.func, ast.Attribute):
        return
    method = call.func.attr
    if method in {
        "get_by_text",
        "get_by_label",
        "get_by_title",
        "get_by_placeholder",
        "get_by_alt_text",
    }:
        yield call
    for key in call.keywords:
        if key.arg in {"has_text", "has_not_text"} or (
            method == "get_by_role" and key.arg == "name"
        ):
            yield key.value


def _pinned_selectors(stmt: ast.stmt, pinned: dict[str, str]) -> str:
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        target = stmt.target if isinstance(stmt, ast.AnnAssign) else stmt.targets[0]
        if isinstance(target, ast.Name):
            return pinned.get(target.id, "")
    return ""


def _consume_token(tokens: list[str], node: ast.expr) -> bool:
    if not tokens or (shape := ast.dump(node)) not in tokens:
        return False
    tokens.remove(shape)
    return True


def _contract(path: str) -> tuple[dict[str, str], int]:
    contract, remaining = CONTRACTS.get(path, ("", 0))
    if not contract:
        return {}, 0
    fixture = Path(__file__).parent / "fixtures" / f"{contract}_contract.json"
    return json.loads(fixture.read_text(encoding="utf-8"))["module_names"], remaining


def _translated_units(tree: ast.Module) -> Iterator[int]:
    """A measured number matcher must not grow a list of translated units."""
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or fn.name not in {"_count", "_duration"}:
            continue
        doc = ast.get_docstring(fn, clean=False)
        # Historical exclusions in _count. Match bare alternatives, not regex character classes.
        existing = {"Sek", "giây", "seg"} if fn.name == "_count" else set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value != doc:
                words = re.findall(r"(?:^|[:|(])([^\W\d_]{2,})(?=[|)]|$)", node.value)
                if set(words) - existing:
                    yield node.lineno


def _label_lines(source: str, path: str = "") -> list[int]:
    pinned, remaining = _contract(path)
    tree = ast.parse(source)
    lines = set(_translated_units(tree)) if path == "_mc_common.py" else set()

    def scan(node: ast.AST, legacy: str, tokens: list[str]) -> None:
        nonlocal remaining
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return  # docstrings
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            allowed = TOKEN_EXPRESSIONS.get(f"{path}:{node.name}", ())
            tokens = [ast.dump(ast.parse(expr, mode="eval").body) for expr in allowed]
        elif isinstance(node, ast.JoinedStr) and _consume_token(tokens, node):
            return
        elif isinstance(node, ast.Call) and any(
            not _consume_token(tokens, arg) for arg in _text_arguments(node)
        ):
            lines.add(node.lineno)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and LABEL.search(node.value.replace("mat-icon[normalize-space()='add']", ""))
        ):
            if remaining and repr(node.value) in legacy:
                remaining -= 1
            else:
                lines.add(node.lineno)
        for child in ast.iter_child_nodes(node):
            scan(child, legacy, tokens)

    for stmt in tree.body:
        scan(stmt, _pinned_selectors(stmt, pinned), [])
    return sorted(lines)


@pytest.mark.parametrize(
    "source",
    [
        """page.locator("button:has-text('Save')")""",
        """page.locator("button:has(i:has-text('Guardar'))")""",
        """page.locator("button:has(i:text-matches('Guardar'))")""",
        """page.locator("//button[normalize-space()='Save']")""",
        """page.locator("//button[.//mat-icon[normalize-space()='Guardar']]")""",
        """page.locator("//button[text()='Speichern']")""",
        """page.locator("xpath=//button[normalize-space(.) = 'Salvar']")""",
        """page.locator("[aria-label*='Aceitar' i]")""",
        """page.locator("text=設定")""",
        """page.locator("div:text-is('OK')")""",
        """page.get_by_text("Aceptar")""",
        """page.get_by_label("Prompt")""",
        """page.get_by_alt_text("Close")""",
        """page.get_by_role("button", name="Enregistrer")""",
        """for label in ("Open", "Abrir"): page.get_by_role("button", name=label)""",
        """for label in ("Open", "Abrir"): buttons.filter(has_text=label)""",
        """for name in ("Open", "Abrir"): buttons.filter(has_text=name)""",
        """buttons.filter(has_text=re.compile(re.escape("Save")))""",
        """buttons.filter(has_text="Open" if en else "Abrir")""",
        """for label in ("Open", "Abrir"): page.locator(f"button:has-text('{label}')")""",
        """buttons.filter(has_text=re.compile("Save|Guardar"))""",
        """page.locator("button", has_text="Weiter")""",
    ],
)
def test_rejects_display_labels(source: str) -> None:
    assert SOURCE_MARKER.search(source)
    assert _label_lines(source) == [1]


def test_existing_cascade_does_not_allow_another_translation() -> None:
    source = """NEW_PROJECT_SELECTORS = (
    "button:has-text('New project')",
    "button:has-text('Ny projekt')",
)
elsewhere = "button:has-text('New project')"
"""
    assert _label_lines(source, "_ui_common.py") == [3, 5]


def test_rerecording_the_fixture_cannot_expand_the_label_budget() -> None:
    limit = CONTRACTS["_ui_common.py"][1]
    labels = """    "button:has-text('New project')",\n""" * (limit + 1)
    assert _label_lines(f"NEW_PROJECT_SELECTORS = (\n{labels})", "_ui_common.py") == [limit + 2]


def test_ignores_examples_and_accepts_structural_anchors_and_tokens() -> None:
    source = """
'''Never use button:has-text('Save').'''
# page.get_by_label("Save")
page.locator("[role='button'][aria-pressed]:has(mat-icon:text-is('add'))")
page.locator("button:has(i.google-symbols:text('close'))")
page.locator("xpath=//button[.//mat-icon[normalize-space()='add']]")
page.locator("a[href*='changelog']")
def _pin_r2v_duration():
    radios.filter(has_text=_duration(wanted))
"""
    assert not _label_lines(source, "_mc_settings_pane.py")


def test_user_input_exceptions_do_not_license_another_use() -> None:
    source = """def _remote_option_tile():
    page.locator("li", has_text=pattern)
    page.locator("div", has_text=pattern)
def translated():
    page.locator("li", has_text=pattern)
    page.get_by_role("option", name=voice_id)
async def _try_select_existing_by_filename():
    page.get_by_alt_text(filename, exact=True)
"""
    assert _label_lines(source, "_video_references.py") == [3, 5, 6]


@pytest.mark.parametrize(
    ("helper", "pattern"),
    [
        ("_count", r"(?!\s*(?:[pPkK]|s\b|Sek|giây|seg|ثاني|ثوان|ثانية|ثانیه))"),
        ("_count", r"\s*(?:[x×]|[-a-zA-Z\s]+|مرات|مرة)?$"),
        ("_duration", r"(?:seconds|segundos)$"),
    ],
)
def test_measured_number_helpers_cannot_grow_translated_unit_lists(
    helper: str, pattern: str
) -> None:
    source = f"def {helper}(label):\n    return re.compile({pattern!r})"
    assert _label_lines(source, "_mc_common.py") == [2]


def test_numeric_regex_syntax_is_not_a_list_of_units() -> None:
    source = r'''
def _count(label):
    """Examples of translated labels (times|veces)."""
    return re.compile(r"^[\s\u200e\u202b]*(?:[x×]\s*)?[0-9\u0660-\u0669](?!\d)(?:x|[a-zA-Z]+)?$")
'''
    assert not _label_lines(source, "_mc_common.py")


def test_transport_selectors_do_not_introduce_display_labels() -> None:
    assert TRANSPORTS.is_dir()
    violations = []
    for path in sorted(TRANSPORTS.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        relative = path.relative_to(TRANSPORTS).as_posix()
        if relative != "_mc_common.py" and not SOURCE_MARKER.search(source):
            continue
        for line in _label_lines(source, relative):
            violations.append(f"{relative}:{line}")
    assert not violations, "Use structural anchors instead of UI labels at " + ", ".join(violations)
