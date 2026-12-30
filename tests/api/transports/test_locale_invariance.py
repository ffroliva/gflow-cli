"""Enforce the locale-invariant selector rule in AGENTS.md on package source."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import re
import tokenize
import unicodedata
from collections.abc import Iterator
from pathlib import Path

import pytest

PACKAGE = Path(__file__).parents[3] / "src/gflow_cli"
TRANSPORTS = PACKAGE / "api/transports"
# Re-recording an existing contract must not silently add more label selectors.
CONTRACTS = {"_ui_common.py": ("ui_transport", 72), "_video_common.py": ("video_mixin", 10)}
LABEL_DIGESTS = {
    "_ui_common.py": "9c4af0d5d4bbd2b1dce9e5a70f7b786f75bbb58883ea118c14a288c1b48bb2f3",
    "_video_common.py": "816fa8b0ff964e15b6b091209d86d08f9ddaba83df1b1fbd74da3bec67a33f2f",
}
LABEL = re.compile(
    r"(?:^|>>\s*)text\s*=|(?:\[\s*|@)(?:aria-label|placeholder|title|alt)"
    r"\s*(?:\)\s*)?(?:[*^$~|!]?=|,)"
    # XPath display values in comparisons or as arguments to string functions.
    r"|(?<![./])\.\s*!?=|\(\s*\.\s*,"
    r"|(?:normalize-space\(\s*(?:\.|text\(\s*\))?\s*\)|text\(\s*\))\s*(?:!?=|,)"
    r"|:(?:has-text|text(?:-is|-matches)?)\(",
    re.IGNORECASE,
)
# Only the ligatures used by the transport qualify as icon anchors.
ICON = re.compile(
    r"""(?:\bi|\bmat-icon|\.google-symbols):text(?:-is)?\(\s*(['"])(?:"""
    r"accessibility_new|add|add_2|apps_spark_2|arrow_back|arrow_drop_down|arrow_forward|"
    r"article_spark|cancel|check|chrome_extension|clear|close|crop_16_9|crop_9_16|crop_free|"
    r"crop_landscape|crop_original|crop_portrait|crop_square|dashboard|delete|download|"
    r"edit_square|grid_view|image|keyboard_double_arrow_right|left_panel_close|left_panel_open|"
    r"personal_recommendations|play_circle|right_panel_open|settings_2|tune|upload|videocam|"
    r"voice_selection)\1\s*\)"
)
CHOOSER = "package:api/_flow_bootstrap.py:_handle_account_chooser"
# Each entry permits one use of a measured token or user input in its original scope.
TOKEN_EXPRESSIONS = {
    CHOOSER: ['page.get_by_text(re.compile(rf"^{re.escape(email)}$", re.IGNORECASE))'],
    "_mc_common.py": [
        """(f"{AGENT_PANEL} button:not(flow-creative-agent-prompt-box button)"""
        """:has(mat-icon:text-is('{ligature}'))" for ligature in ("right_panel_close", "close"))"""
    ],
    "_mc_direct_command.py:active_direct_command": ['''f"mat-icon:text-is('{lig}')"'''],
    "agent_only_composer.py:_check_radio": ['''f"mat-icon:text-is('{radio}')"'''],
    "agent_only_composer.py:_aspect_label": ['''f"mat-icon:text-is('{ligature}')"'''],
    "migrated_upscale.py:_settled_menu_item": ["menu_token_pattern(token)"],
    "migrated_upscale.py:offered_default_scale": ["menu_token_pattern(token)"],
    "_mc_common.py:_ligature": ["_exact(name)"],
    "_mc_common.py:_select_resolution": ["re.compile(re.escape(resolution))"],
    "_mc_settings_pane.py:_resolution_radio": [
        r're.compile(rf"^\s*{re.escape(token)}\s*$", re.IGNORECASE)',
    ],
    "_mc_settings_pane.py:_pin_r2v_duration": ["_duration(wanted)"],
    "_mc_settings_pane.py:_numeric_radio": [
        '_count("x1")',
        "_count(wanted)",
        "_duration(wanted)",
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


def _tokens(scope: str) -> list[str]:
    return [
        ast.dump(ast.parse(expr, mode="eval").body) for expr in TOKEN_EXPRESSIONS.get(scope, ())
    ]


def _consume_token(tokens: list[str], node: ast.expr) -> bool:
    if not tokens or (shape := ast.dump(node)) not in tokens:
        return False
    tokens.remove(shape)
    return True


def _uses_label(value: str) -> bool:
    value = re.sub(r"\bstring-length\s*\(\s*@[\w-]+\s*\)", "", value)
    return bool(LABEL.search(ICON.sub("", value).replace("mat-icon[normalize-space()='add']", "")))


def _contract(path: str) -> tuple[dict[str, str], int]:
    contract, remaining = CONTRACTS.get(path, ("", 0))
    if not contract:
        return {}, 0
    fixture = Path(__file__).parent / "fixtures" / f"{contract}_contract.json"
    pinned = json.loads(fixture.read_text(encoding="utf-8"))["module_names"]
    # The fixtures store reprs, including enum-keyed dictionaries. Pin only label literals.
    labels = [
        (name, value)
        for name, entry in pinned.items()
        for token in tokenize.generate_tokens(io.StringIO(entry).readline)
        if token.type == tokenize.STRING and _uses_label(value := ast.literal_eval(token.string))
    ]
    if hashlib.sha256(json.dumps(sorted(labels)).encode()).hexdigest() != LABEL_DIGESTS[path]:
        return {}, 0
    return pinned, remaining


# Ignore group metadata and structural classes. Keep the group bodies and any other
# class members visible, including translated units written as escaped code points.
NUMERIC_SYNTAX = re.compile(
    r"\(\?(?:[aiLmsux-]+[:)]|P<\w+>|P=\w+\)|\(\w+\)|#[^)]*\))"
    r"|\[(?:[a-zA-Z]-[a-zA-Z]|[pPkKxXsS×\d_-]|\\[dswDSW])+\]"
    r"|\[\\u3400-\\u9fff\\uac00-\\ud7a3\]"
    r"|\\(u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|x[0-9a-fA-F]{2}|N\{[^{}]+\}|[0-7]{3}|0[0-7]{1,2})"
    r"|\\."
)


def _regex_literal(match: re.Match[str]) -> str:
    escape = match[1]
    if not escape:
        return " "
    if escape.isdigit():  # Only octal escapes enter this group. Backreferences do not.
        return chr(int(escape, 8))
    try:
        if escape.startswith("N{"):
            return unicodedata.lookup(escape[2:-1])
        return chr(int(escape[1:], 16))
    except (KeyError, ValueError):
        return " "


def _translated_units(tree: ast.Module) -> Iterator[int]:
    """A measured number matcher must not grow a list of translated units."""
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or fn.name not in {"_count", "_duration"}:
            continue
        doc = ast.get_docstring(fn, clean=False)
        for node in ast.walk(fn):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value != doc:
                literal = NUMERIC_SYNTAX.sub(_regex_literal, node.value)
                if any(
                    len(word) > 1 or word.lower() not in {"x", "s"}
                    for word in re.findall(r"[^\W\d_]+", literal)
                ):
                    yield node.lineno


def _reads_recorded_email(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """The profile read must be the first and only binding of the fallback address."""
    # Arguments, aliases, except clauses and pattern captures can bind without Name(Store).
    references = sorted(
        (
            node
            for node in ast.walk(fn)
            if any(
                getattr(node, key, None) == "email"
                for key in ("id", "arg", "name", "asname", "rest")
            )
        ),
        key=lambda node: (node.lineno, node.col_offset),
    )
    return all(
        isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) for node in references[1:]
    ) and any(
        isinstance(stmt, ast.Assign)
        and stmt.targets == references[:1]
        and ast.unparse(stmt.value) == "read_account_file(self.profile_dir)"
        for stmt in fn.body
    )


def _label_lines(source: str, path: str = "") -> list[int]:
    pinned, remaining = _contract(path)
    tree = ast.parse(source)
    lines = set(_translated_units(tree)) if path == "_mc_common.py" else set()
    # A second definition with the same name cannot renew a consumed allowance.
    scopes = {k: _tokens(k) for k in TOKEN_EXPRESSIONS if k.startswith(f"{path}:")}

    def scan(node: ast.AST, legacy: str, tokens: list[str]) -> None:
        nonlocal remaining
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            return  # docstrings
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            key = f"{path}:{node.name}"
            tokens = scopes.get(key, [])
            if key == CHOOSER and not _reads_recorded_email(node):
                tokens = []
        elif isinstance(node, (ast.JoinedStr, ast.GeneratorExp)) and _consume_token(tokens, node):
            return
        elif isinstance(node, ast.Call) and any(
            not _consume_token(tokens, arg) for arg in _text_arguments(node)
        ):
            lines.add(node.lineno)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and _uses_label(node.value)
        ):
            if remaining and repr(node.value) in legacy:
                remaining -= 1
            else:
                lines.add(node.lineno)
        for child in ast.iter_child_nodes(node):
            scan(child, legacy, tokens)

    module_tokens = _tokens(path)
    for stmt in tree.body:
        scan(stmt, _pinned_selectors(stmt, pinned), module_tokens)
    return sorted(lines)


@pytest.mark.parametrize(
    "source",
    [
        """page.locator("button:has-text('Save')")""",
        """page.locator("button:has(i:has-text('Guardar'))")""",
        """page.locator("button:has(i:text('Guardar'))")""",
        """page.locator("button:has(i:text-is('close '))")""",
        """page.locator("button:has(mat-icon:text-is('Save'))")""",
        """page.locator("button:has(i.google-symbols:text-is('guardar'))")""",
        """page.locator("button:has(i:text('save_now'))")""",
        """page.locator("xpath=//button[.='Save']")""",
        """page.locator("xpath=//button[not(.='Save')]")""",
        """page.locator("xpath=//button[.='Save' and @disabled]")""",
        """page.locator("xpath=//button[.!='Save' or @disabled]")""",
        """page.locator("xpath=//button[text()!='Save']")""",
        """page.locator("xpath=//button[normalize-space(.)!='Save']")""",
        """page.locator("xpath=//button[@aria-label='Save']")""",
        """page.locator("//button[normalize-space(@title) = 'Preview']")""",
        """page.locator("//button[string-length(@title) != 0 and @title='Save']")""",
        """page.locator("//button[contains(@title, 'Guardar')]")""",
        """page.locator("//input[starts-with(@placeholder, 'Search')]")""",
        """page.locator("//img[normalize-space(@alt) = 'Preview']")""",
        """page.locator("//button[ . = 'Guardar' ]")""",
        """page.locator("[aria-" "label='Save']")""",
        """page.locator("button:has(i:text-matches('Guardar'))")""",
        """page.locator("//button[normalize-space()='Save']")""",
        """page.locator("//button[.//mat-icon[normalize-space()='Guardar']]")""",
        """page.locator("//button[text()='Speichern']")""",
        """page.locator("xpath=//button[contains(text(), 'Save')]")""",
        """page.locator("//button[contains(., 'Guardar')]")""",
        """page.locator("//button[starts-with( . , 'Sauver')]")""",
        """page.locator("//button[starts-with(normalize-space(.), 'Save')]")""",
        """page.locator("//button[contains(normalize-space(text()), 'Salvar')]")""",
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


def test_replacing_a_label_and_recording_it_again_still_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = (TRANSPORTS / "_ui_common.py").read_text(encoding="utf-8")
    fixture = Path(__file__).parent / "fixtures/ui_transport_contract.json"
    target = tmp_path / fixture.name
    old, new = "button:has-text('New project')", "button:has-text('Ny projekt')"
    target.write_text(fixture.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
    monkeypatch.setitem(CONTRACTS, "_ui_common.py", (str(tmp_path / "ui_transport"), 72))
    assert _label_lines(source.replace(old, new), "_ui_common.py")


def test_panel_icon_loop_cannot_replace_a_ligature_with_a_label() -> None:
    source = (TRANSPORTS / "_mc_common.py").read_text(encoding="utf-8")
    changed = source.replace('("right_panel_close", "close")', '("right_panel_close", "Cerrar")')
    assert _label_lines(changed, "_mc_common.py")


def test_ignores_examples_and_accepts_structural_anchors_and_tokens() -> None:
    source = """
'''Never use button:has-text('Save').'''
# page.get_by_label("Save")
page.locator("[role='button'][aria-pressed]:has(mat-icon:text-is('add'))")
page.locator("button:has(i.google-symbols:text('close'))")
page.locator("xpath=//button[.//mat-icon[normalize-space()='add']]")
page.locator("//button[contains(@class, 'primary') and starts-with(@data-id, 'cta-')]")
page.locator("//button[@aria-label and @aria-pressed='true']")
page.locator("//button[string-length(@title) = 0]")
page.locator("//button[string-length( @aria-label ) != 0]")
page.locator("button[aria-label][aria-labelledby='toolbar']")
page.locator("a[href*='changelog']")
def _pin_r2v_duration():
    radios.filter(has_text=_duration(wanted))
"""
    assert not _label_lines(source, "_mc_settings_pane.py")


def test_xpath_dot_comparisons_do_not_confuse_structural_conditions() -> None:
    source = """
page.locator("xpath=//button[.//mat-icon]")
page.locator("xpath=//button[not(.//mat-icon)]")
page.locator("xpath=//button[@disabled and @aria-pressed]")
page.locator("xpath=//button[string-length(@title) != 0]")
"""
    assert not _label_lines(source)


def test_spaced_icon_call_keeps_allowlist_without_allowing_spaced_labels() -> None:
    assert not _label_lines("page.locator(\"i:text-is( 'close' )\")")
    assert _label_lines("page.locator(\"i:text-is( 'Save' )\")") == [1]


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
        ("_count", r"(?:Sek|giây|seg)$"),
        ("_duration", r"\x5b(?:seconds|segundos)\x5d"),
        ("_duration", r"(?:seconds?|segundos?)$"),
        ("_duration", r"(?:seconds\s*|segundos\s*)$"),
        ("_count", r"(?:times\s*|veces\s*)$"),
        ("_duration", r"^\d+\s*secondes\s*$"),
        ("_duration", r"^\uFEFF?\d+\x20(?:seconds|segundos)$"),
        ("_duration", r"(?i)^(?P<number>\d+)(?P<unit>seconds|segundos)$"),
        ("_count", r"^(?i:\d+(?:times|veces))$"),
        ("_count", r"(?i)^\d+[x秒]$"),
        ("_count", r"(?:\s*vez\S*|\s*مرات\s+)$"),
        ("_count", r"(?:\bveces\b|\btimes\b)$"),
        ("_count", r"(?:veces?\b|times?\b)$"),
    ],
)
def test_measured_number_helpers_cannot_grow_translated_unit_lists(
    helper: str, pattern: str
) -> None:
    source = f"def {helper}(label):\n    return re.compile({pattern!r})"
    assert _label_lines(source, "_mc_common.py") == [2]


@pytest.mark.parametrize(
    ("helper", "pattern"),
    [
        ("_duration", r"(?:\u79d2|\u79d2\u9418)$"),
        ("_duration", r"\u0073\U00000065\x63\N{LATIN SMALL LETTER O}\u006e\x64\u0073$"),
        ("_count", r"\U00000074\u0069\x6d\N{LATIN SMALL LETTER E}\x73$"),
    ],
)
def test_escaped_translated_units_are_rejected(helper: str, pattern: str) -> None:
    source = f"def {helper}(label):\n    return re.compile({pattern!r})"
    assert _label_lines(source, "_mc_common.py") == [2]


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?:秒|초)$",
        r"(?:\u79d2|\ucd08)$",
        r"(?:[秒]|[초])$",
        r"[秒초]$",
        r"(?:[\u79d2]|[\ucd08])$",
        r"[\u79d2\ucd08]$",
        r"[\N{CJK UNIFIED IDEOGRAPH-79D2}\N{HANGUL SYLLABLE CO}]$",
    ],
)
def test_single_character_translated_units_are_rejected(pattern: str) -> None:
    source = f"def _duration(label):\n    return re.compile({pattern!r})"
    assert _label_lines(source, "_mc_common.py") == [2]


def test_octal_regex_literals_are_decoded_without_treating_backreferences_as_octal() -> None:
    octal = r"(?:\163\145\147\165\156\144\157\163)$"
    backreference = r"^(x)\1$"
    octal_source = f"def _duration(label):\n    return re.compile({octal!r})"
    backreference_source = f"def _count(label):\n    return re.compile({backreference!r})"
    assert _label_lines(octal_source, "_mc_common.py") == [2]
    assert not _label_lines(backreference_source, "_mc_common.py")


def test_numeric_regex_syntax_is_not_a_list_of_units() -> None:
    source = r'''
def _count(label):
    """Examples of translated labels (times|veces)."""
    return re.compile(r"^[\s\u200e\u202b]*(?:[x×]\s*)?[0-9\u0660-\u0669](?!\d)(?:x|[a-zA-Z]+)?$")
'''
    assert not _label_lines(source, "_mc_common.py")


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?i)^\d+s$",
        r"^(?i:x)(?-i:\d+)$",
        r"^(?P<count>\d+)(?:x(?P=count))?$",
        r"^\d+(?![PpKkXx]\b)$",
        r"^[xX×]\d+$",
        r"^\d+(?:[a-zA-Z\s]+)?$",
        r"^(?#numeric token)\d+$",
    ],
)
def test_regex_metadata_and_numeric_classes_are_not_display_words(pattern: str) -> None:
    re.compile(pattern)
    source = f"def _count(label):\n    return re.compile({pattern!r})"
    assert not _label_lines(source, "_mc_common.py")


@pytest.mark.parametrize(
    "escape", [r"\uFEFF", r"\U0000FEFF", r"\xAF", r"\N{ZERO WIDTH NO-BREAK SPACE}"]
)
def test_numeric_patterns_with_escaped_code_points(escape: str) -> None:
    pattern = rf"^{escape}?\d+$"
    assert re.fullmatch(pattern, "123")
    source = f"def _duration(label):\n    return re.compile({pattern!r})"
    assert not _label_lines(source, "_mc_common.py")


def _label_locations(package: Path) -> Iterator[str]:
    transports = package / "api/transports"
    for path in sorted(package.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        relative = path.relative_to(package).as_posix()
        # Only transport files may inherit the historical fixture and token budgets.
        scope = (
            path.relative_to(transports).as_posix()
            if path.is_relative_to(transports)
            else f"package:{relative}"
        )
        for line in _label_lines(source, scope):
            yield f"{relative}:{line}"


def test_package_guard_scans_browser_code_outside_transports(tmp_path: Path) -> None:
    (tmp_path / "api/transports").mkdir(parents=True)
    (tmp_path / "api/_ui_common.py").write_text(
        """NEW_PROJECT_SELECTORS = ("button:has-text('New project')",)""", encoding="utf-8"
    )
    (tmp_path / "auth").mkdir()
    (tmp_path / "auth/chooser.py").write_text(
        'page.get_by_role("button", name="Enregistrer")', encoding="utf-8"
    )
    assert list(_label_locations(tmp_path)) == ["api/_ui_common.py:1", "auth/chooser.py:1"]


def test_chooser_email_exception_is_scoped_and_anchored(tmp_path: Path) -> None:
    (tmp_path / "api/transports").mkdir(parents=True)
    call = 'page.get_by_text(re.compile(rf"^{re.escape(email)}$", re.IGNORECASE))'
    source = (
        "async def _handle_account_chooser(self, page):\n"
        "    email = read_account_file(self.profile_dir)\n"
        f"    {call}\n    {call}\n"
    )
    bootstrap = "api/_flow_bootstrap.py"
    (tmp_path / bootstrap).write_text(source + source, encoding="utf-8")
    (tmp_path / "api/transports/_flow_bootstrap.py").write_text(source, encoding="utf-8")
    assert list(_label_locations(tmp_path)) == [
        "api/_flow_bootstrap.py:4",
        "api/_flow_bootstrap.py:7",
        "api/_flow_bootstrap.py:8",
        "api/transports/_flow_bootstrap.py:3",
        "api/transports/_flow_bootstrap.py:4",
    ]
    for fragment in ("^", "$", "re.escape", "_handle_account_chooser"):
        changed = source.replace(fragment, "other" if fragment.startswith("_") else "")
        assert _label_lines(changed, f"package:{bootstrap}") == [3, 4]


@pytest.mark.parametrize(
    "assignment",
    ['email = "Next"', 'email = read_account_file(self.profile_dir)\n    email = "Next"'],
)
def test_chooser_cannot_match_a_display_word_bound_to_email(assignment: str) -> None:
    source = (
        "async def _handle_account_chooser(self, page):\n"
        f"    {assignment}\n"
        '    page.get_by_text(re.compile(rf"^{re.escape(email)}$", re.IGNORECASE))'
    )
    assert _label_lines(source, "package:api/_flow_bootstrap.py")


@pytest.mark.parametrize(
    "lookup",
    [
        '(lambda email: {call})("Next")',
        'match "Next":\n        case email:\n            {call}',
        "try:\n        pass\n    except ValueError as email:\n        {call}",
    ],
)
def test_chooser_cannot_shadow_the_recorded_address(lookup: str) -> None:
    call = 'page.get_by_text(re.compile(rf"^{re.escape(email)}$", re.IGNORECASE))'
    source = (
        "async def _handle_account_chooser(self, page):\n"
        "    email = read_account_file(self.profile_dir)\n"
        f"    {lookup.format(call=call)}"
    )
    assert _label_lines(source, "package:api/_flow_bootstrap.py")


def test_chooser_cannot_consume_a_default_before_reading_the_profile() -> None:
    source = (
        'async def _handle_account_chooser(self, page, email="Next"):\n'
        '    page.get_by_text(re.compile(rf"^{re.escape(email)}$", re.IGNORECASE))\n'
        "    email = read_account_file(self.profile_dir)"
    )
    assert _label_lines(source, "package:api/_flow_bootstrap.py")


def test_transport_selectors_do_not_introduce_display_labels() -> None:
    assert TRANSPORTS.is_dir()
    violations = list(_label_locations(PACKAGE))
    assert not violations, "Use structural anchors instead of UI labels at " + ", ".join(violations)
