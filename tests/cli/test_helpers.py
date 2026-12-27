"""Helper relocation tests + negative import test (drift prevention).

Step 4b.0 findings (recorded for future maintainers):

* The pre-relocation implementations of ``_resolve_profile`` and
  ``_make_provider_dir`` in ``src/gflow_cli/cli_image.py:81-104`` and
  ``src/gflow_cli/cli_video.py:37-60`` were **byte-identical** — no drift
  to reconcile.
* ``_resolve_profile(profile)``:
    - returns *profile* verbatim if truthy;
    - otherwise delegates to ``profile_store.resolve_profile(None)`` which
      follows this precedence chain (see ``profile_store.py:161-174``):
      ``GFLOW_CLI_PROFILE`` env > config.toml default >
      single discovered profile under $GFLOW_CLI_HOME > raise.
    - The helper does **not** consult ``Settings()`` / pydantic-settings
      auto-binding — the env-var read happens inside ``profile_store``
      via ``os.environ.get``.
* ``_make_provider_dir(profile_name)``:
    - calls ``auth_mod.profile_dir(name)`` which resolves to
      ``$GFLOW_CLI_HOME/profile_<name>``;
    - **exits with code 2 if the directory does not exist** (it does NOT
      create one). It does NOT read ``GFLOW_CLI_OUTPUT_DIR``.

The test for ``_make_provider_dir`` therefore pre-creates the profile
directory under ``GFLOW_CLI_HOME`` rather than expecting the helper to
mkdir, as the plan's Step 4b.1 boilerplate had assumed.
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import Mock

import pytest

# Anchor module paths on this test file's location so the AST-based negative
# import test works regardless of pytest's CWD (H_py-rev fix from the plan).
# tests/cli/test_helpers.py -> repo root is two levels up.
_REPO_ROOT = Path(__file__).parent.parent.parent
_CLI_IMAGE_PATH = _REPO_ROOT / "src" / "gflow_cli" / "cli_image.py"
_CLI_VIDEO_PATH = _REPO_ROOT / "src" / "gflow_cli" / "cli_video.py"


def _toplevel_function_names(path: Path) -> set[str]:
    """Return the set of top-level ``def`` names in *path* (no classes, no nested)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    # Match BOTH FunctionDef and AsyncFunctionDef — a future regression that
    # re-introduces the helper as ``async def`` would otherwise silently pass.
    return {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def test_helpers_relocated_to_cli_helpers_module() -> None:
    """Both helpers must be importable from ``gflow_cli._cli_helpers``."""
    from gflow_cli import _cli_helpers

    assert callable(_cli_helpers._resolve_profile)
    assert callable(_cli_helpers._make_provider_dir)
    assert callable(_cli_helpers._validate_project_id)
    assert _cli_helpers._FLOW_ID_RE.fullmatch("PROJ123")


@pytest.mark.parametrize(
    "module_path",
    [_CLI_IMAGE_PATH, _CLI_VIDEO_PATH],
    ids=["cli_image", "cli_video"],
)
def test_no_local_helper_definitions_in_cli_modules(module_path: Path) -> None:
    """Negative test — drift prevention. After T4b, neither ``cli_image.py``
    nor ``cli_video.py`` defines ``_resolve_profile`` or ``_make_provider_dir``
    locally; they import from ``gflow_cli._cli_helpers``. ``_validate_project_id``
    (the shared ``--project`` id allowlist) was byte-identically duplicated in both
    modules before being relocated here too — pin the same guard so it can't drift
    back.
    """
    assert module_path.exists(), f"Expected source file at {module_path}"
    names = _toplevel_function_names(module_path)
    assert "_resolve_profile" not in names, (
        f"{module_path} still defines _resolve_profile locally — "
        "import from gflow_cli._cli_helpers instead."
    )
    assert "_make_provider_dir" not in names, (
        f"{module_path} still defines _make_provider_dir locally — "
        "import from gflow_cli._cli_helpers instead."
    )
    assert "_validate_project_id" not in names, (
        f"{module_path} still defines _validate_project_id locally — "
        "import from gflow_cli._cli_helpers instead."
    )


def test_resolve_profile_returns_explicit_when_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the caller passes a non-empty *profile* arg, ``_resolve_profile``
    must return it verbatim — no env, config.toml, or filesystem lookup."""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    reset_settings()
    try:
        from gflow_cli._cli_helpers import _resolve_profile

        assert _resolve_profile("experiments") == "experiments"
    finally:
        reset_settings()


def test_resolve_profile_falls_back_to_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When *profile* is None, ``_resolve_profile`` delegates to
    ``profile_store.resolve_profile`` which reads ``GFLOW_CLI_PROFILE`` second
    in its precedence chain (after the CLI flag, before the config.toml default).
    """
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    monkeypatch.setenv("GFLOW_CLI_PROFILE", "work")
    reset_settings()
    try:
        from gflow_cli._cli_helpers import _resolve_profile

        assert _resolve_profile(None) == "work"
    finally:
        reset_settings()


def test_resolve_profile_exits_2_and_lists_bracketed_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Several profiles and no default → ``sys.exit(2)`` naming every candidate.

    The sibling ``NoProfilesError`` arm ("run `gflow auth login`") is already
    covered by ``tests/features/auth.feature``; this is the other one, and it is
    the one carrying user-controlled text: ``NoDefaultProfileError`` builds its
    message out of the discovered directory names.

    Rich reads a lowercase ``[...]`` run as a style tag and, when the style will
    not parse, drops it from the output without a word. So an unescaped
    ``f"[yellow]{exc}[/yellow]"`` prints "Available: alpha, beta" for a profile
    actually called ``alpha[chain]`` — a name the user then cannot pass back to
    ``gflow auth use``. ``escape()`` (#813) is what keeps it; reverting it at
    ``_cli_helpers.py``'s ``NoDefaultProfileError`` print turns this red.
    """
    import re

    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    monkeypatch.delenv("GFLOW_CLI_PROFILE", raising=False)
    monkeypatch.setenv("COLUMNS", "300")  # no soft wrap inside the token
    reset_settings()
    try:
        (tmp_path / "profile_alpha[chain]").mkdir(parents=True)
        (tmp_path / "profile_beta").mkdir(parents=True)

        from gflow_cli._cli_helpers import _resolve_profile

        with pytest.raises(SystemExit) as excinfo:
            _resolve_profile(None)
        assert excinfo.value.code == 2

        plain = " ".join(re.sub(r"\x1b\[[0-9;]*m", "", capsys.readouterr().out).split())
        assert "Cannot pick a default profile" in plain
        assert "alpha[chain]" in plain
        assert "beta" in plain
    finally:
        reset_settings()


def test_make_provider_dir_returns_existing_profile_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_make_provider_dir`` returns ``$GFLOW_CLI_HOME/profile_<name>`` when
    that directory already exists. It does NOT create it — that responsibility
    belongs to ``gflow auth login`` (see ``auth.login``)."""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    reset_settings()
    try:
        # Pre-create the profile dir to simulate a prior `gflow auth login`.
        pdir = tmp_path / "profile_experiments"
        pdir.mkdir(parents=True, exist_ok=True)

        from gflow_cli._cli_helpers import _make_provider_dir

        result = _make_provider_dir("experiments")
        assert result == pdir
        assert result.exists() and result.is_dir()
    finally:
        reset_settings()


def test_make_provider_dir_exits_when_profile_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_make_provider_dir`` calls ``sys.exit(2)`` if the profile dir is
    absent (user must run ``gflow auth login`` first). This is the documented
    behaviour from the pre-relocation implementations."""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    reset_settings()
    try:
        from gflow_cli._cli_helpers import _make_provider_dir

        with pytest.raises(SystemExit) as excinfo:
            _make_provider_dir("nonexistent")
        assert excinfo.value.code == 2
    finally:
        reset_settings()


def test_apply_tool_option_no_tools_is_identity() -> None:
    from gflow_cli._cli_helpers import apply_tool_option

    sent, original, applied = apply_tool_option("cat", (), category="image", quiet=True)
    assert sent == "cat"
    assert original is None
    assert applied is None


def test_apply_tool_option_forwards_storyboard_panels(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli import _cli_helpers
    from gflow_cli.tools.expander import ExpansionResult

    apply = Mock(return_value=ExpansionResult("chase", "expanded", True))
    monkeypatch.setattr(_cli_helpers, "apply_tool", apply)
    _, _, applied = _cli_helpers.apply_tool_option(
        "chase", ("storyboard:panels=6",), category="video", quiet=True
    )
    assert apply.call_args.args[2] == {"panels": "6"}
    assert applied is not None and applied.params_dict() == {"panels": "6"}


def test_apply_tool_option_validates_panels_before_expanding_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import click

    from gflow_cli import _cli_helpers

    apply = Mock()
    monkeypatch.setattr(_cli_helpers, "apply_tool", apply)
    with pytest.raises(click.UsageError, match="panels"):
        _cli_helpers.apply_tool_option(
            "chase", ("creative-director", "storyboard:panels=0"), category="video", quiet=True
        )
    apply.assert_not_called()


@pytest.mark.parametrize("value", ["0", "-1", "21", "99", "abc", "true"])
def test_image_t2i_rejects_invalid_panels_before_generation_setup(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    from click.testing import CliRunner

    from gflow_cli.cli import main

    resolve_profile = Mock(side_effect=AssertionError("generation setup started"))
    monkeypatch.setattr("gflow_cli.cli_image._resolve_profile", resolve_profile)
    result = CliRunner().invoke(
        main, ["image", "t2i", "chase", "--tool", f"storyboard:panels={value}"]
    )
    assert result.exit_code == 2, result.output
    assert "panels" in result.output
    resolve_profile.assert_not_called()


def test_apply_tool_option_warns_and_falls_back_when_expansion_fails(monkeypatch) -> None:
    from gflow_cli import _cli_helpers
    from gflow_cli.tools.expander import ExpansionResult

    monkeypatch.setattr(
        _cli_helpers,
        "apply_tool",
        lambda spec, prompt, options, **kwargs: ExpansionResult(prompt, prompt, False),
    )
    warnings: list[dict[str, str]] = []
    sent, original, applied = _cli_helpers.apply_tool_option(
        "story premise", ("storyboard",), category="video", quiet=True, warning_sink=warnings
    )

    assert sent == "story premise"
    assert original is None
    assert applied is not None and applied.outcome == "skipped"  # on record, not applied (#2237)
    assert warnings[0]["type"] == "prompt_tool_fallback"
    assert "expansion failed" in warnings[0]["message"]


def test_apply_tool_option_warns_when_llm_is_not_configured(monkeypatch) -> None:
    from gflow_cli import _cli_helpers
    from gflow_cli.tools.expander import ExpansionResult

    monkeypatch.setattr(
        _cli_helpers,
        "apply_tool",
        lambda spec, prompt, options, **kwargs: ExpansionResult(
            prompt, prompt, False, "prompt-tool LLM is not configured"
        ),
    )
    warnings: list[dict[str, str]] = []
    _cli_helpers.apply_tool_option(
        "story premise", ("storyboard",), category="video", quiet=True, warning_sink=warnings
    )

    assert "not configured" in warnings[0]["message"]
    assert "GFLOW_CLI_LLM_API_KEY" in warnings[0]["message"]


_TAIL = (
    "the prompt was sent unchanged. Check GFLOW_CLI_LLM_BASE_URL / GFLOW_CLI_LLM_API_KEY, "
    'or run `gflow tools run <tool> "test" --json` to see why.'
)


@pytest.mark.parametrize(
    ("failure_reason", "reason"),
    [
        ("prompt-tool LLM is not configured", "the prompt-tool LLM is not configured"),
        ("prompt-tool LLM request failed", "prompt expansion failed"),
    ],
)
def test_tool_skipped_warning_text(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure_reason: str,
    reason: str,
) -> None:
    from gflow_cli import _cli_helpers
    from gflow_cli.tools.expander import ExpansionResult

    monkeypatch.setattr(
        _cli_helpers,
        "apply_tool",
        lambda spec, prompt, options, **kwargs: ExpansionResult(
            prompt, prompt, False, failure_reason
        ),
    )
    monkeypatch.setattr(_cli_helpers, "_tool_skip_notified", False)
    _cli_helpers.apply_tool_option("story", ("storyboard",), category="video", quiet=False)

    err = capsys.readouterr().err
    assert f"Storyboard Creator skipped — {reason}; {_TAIL}" in " ".join(err.split())
    assert err.count("GFLOW_CLI_LLM_API_KEY") == 1
    assert err.count("GFLOW_CLI_LLM_BASE_URL") == 1


def test_not_configured_does_not_depend_on_the_reason_wording(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli import _cli_helpers
    from gflow_cli.tools import expander

    monkeypatch.setattr(expander, "NOT_CONFIGURED", "reworded: no LLM")
    monkeypatch.setattr(_cli_helpers, "_tool_skip_notified", True)
    for name in ("GFLOW_CLI_LLM_API_KEY", "GFLOW_CLI_LLM_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("gflow_cli.config._env_files", tuple)
    from gflow_cli.config import reset_settings

    reset_settings()
    warnings: list[dict[str, str]] = []
    _cli_helpers.apply_tool_option(
        "story", ("storyboard",), category="video", quiet=True, warning_sink=warnings
    )
    reset_settings()

    assert "not configured" in warnings[0]["message"]


def test_apply_tool_option_unknown_tool_raises_usage_error() -> None:
    import click
    import pytest

    from gflow_cli._cli_helpers import apply_tool_option

    with pytest.raises(click.UsageError):
        apply_tool_option("cat", ("nope",), category="image", quiet=True)


def test_apply_tool_option_runs_creative_director(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli import _cli_helpers
    from gflow_cli.tools.expander import ExpansionResult

    monkeypatch.setattr(
        _cli_helpers,
        "apply_tool",
        lambda spec, text, options, **kw: ExpansionResult(
            original=text, expanded="EXPANDED", was_expanded=True
        ),
    )
    sent, original, applied = _cli_helpers.apply_tool_option(
        "cat", ("creative-director",), category="image", quiet=True
    )
    assert sent == "EXPANDED"
    assert original == "cat"
    # The applied-tool snapshot is built from the real spec (not apply_tool's
    # monkeypatched output) for metadata_json.tool recording.
    assert applied is not None
    assert applied.name == "creative-director"
    assert applied.version == "1"
    assert len(applied.config_hash) == 64


def test_apply_tool_option_wrong_category_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    import click
    import pytest

    from gflow_cli._cli_helpers import apply_tool_option
    from gflow_cli.tools.spec import ToolConfig, ToolSpec

    video_only = ToolSpec(
        name="vid",
        title="Vid",
        description="d",
        category="video",
        version="1",
        config=ToolConfig(system_template="t"),
    )
    # get_tool is imported function-locally, so patch the registry source.
    monkeypatch.setattr("gflow_cli.tools.registry.get_tool", lambda name: video_only)
    with pytest.raises(click.UsageError):
        apply_tool_option("cat", ("vid",), category="image", quiet=True)


def test_parse_tool_spec_handles_options() -> None:
    from gflow_cli._cli_helpers import _parse_tool_spec

    assert _parse_tool_spec("creative-director") == ("creative-director", {})
    assert _parse_tool_spec("creative-director:style=cinema") == (
        "creative-director",
        {"style": "cinema"},
    )
    assert _parse_tool_spec("name:") == ("name", {})
    assert _parse_tool_spec("name:a=1,b=2") == ("name", {"a": "1", "b": "2"})


def test_apply_tool_option_unknown_option_key_raises_usage_error() -> None:
    """An option key not declared in the tool's options_schema → UsageError."""
    import click

    from gflow_cli._cli_helpers import apply_tool_option

    with pytest.raises(click.UsageError, match="unknown option"):
        apply_tool_option(
            "cat",
            ("creative-director:unknown_key=foo",),
            category="image",
            quiet=True,
        )


def test_apply_tool_option_unknown_style_raises_usage_error() -> None:
    """A style value that is not a declared domain → UsageError."""
    import click

    from gflow_cli._cli_helpers import apply_tool_option

    with pytest.raises(click.UsageError, match="unknown image style"):
        apply_tool_option(
            "cat",
            ("creative-director:style=cinmaaatic",),
            category="image",
            quiet=True,
        )


def test_apply_tool_option_rejects_cross_category_style() -> None:
    """An image generation must reject a video-only style and vice versa
    (category-gated domain resolution, review fold-in)."""
    import click

    from gflow_cli._cli_helpers import apply_tool_option

    # "cinematic" is a video domain — invalid on an image command.
    with pytest.raises(click.UsageError, match="unknown image style 'cinematic'"):
        apply_tool_option(
            "cat", ("creative-director:style=cinematic",), category="image", quiet=True
        )
    # "cinema" is an image domain — invalid on a video command.
    with pytest.raises(click.UsageError, match="unknown video style 'cinema'"):
        apply_tool_option("cat", ("creative-director:style=cinema",), category="video", quiet=True)


def test_apply_tool_option_valid_style_does_not_raise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A recognized style value must pass validation and reach apply_tool."""
    from gflow_cli import _cli_helpers
    from gflow_cli.tools.expander import ExpansionResult

    monkeypatch.setattr(
        _cli_helpers,
        "apply_tool",
        lambda spec, text, options, **kw: ExpansionResult(
            original=text, expanded="EXPANDED", was_expanded=True
        ),
    )
    sent, original, _applied = _cli_helpers.apply_tool_option(
        "cat",
        ("creative-director:style=cinema",),
        category="image",
        quiet=True,
    )
    assert sent == "EXPANDED"
    assert original == "cat"


def test_slugify_project_name() -> None:
    from gflow_cli._cli_helpers import slugify_project_name

    assert slugify_project_name(None) == "gflow-project"
    assert slugify_project_name("") == "gflow-project"
    assert slugify_project_name("   ") == "gflow-project"
    assert slugify_project_name("!!!") == "gflow-project"

    assert slugify_project_name("A cute cat!") == "a-cute-cat"
    assert slugify_project_name("A cute cat!", prefix="myprefix") == "a-cute-cat"
    assert slugify_project_name(None, prefix="myprefix") == "myprefix-project"

    assert (
        slugify_project_name("  Complex,  with  multiple...  punctuation marks!!  ")
        == "complex-with-multiple-punctuation-marks"
    )

    long_prompt = (
        "A very long prompt description that goes on and on and exceeds forty characters"
        " comfortably"
    )
    slug = slugify_project_name(long_prompt)
    assert len(slug) <= 40
    assert not slug.endswith("-")
    assert slug == "a-very-long-prompt-description-that-goes"


def test_handle_gflow_error_displays_remediation_hint(capsys: pytest.CaptureFixture[str]) -> None:
    from gflow_cli._cli_helpers import _handle_gflow_error
    from gflow_cli.errors import ContentPolicyError

    exc = ContentPolicyError("Prompt violates policy")
    code = _handle_gflow_error(exc, cli_command="test")
    captured = capsys.readouterr()
    assert code == 5
    assert exc.title in captured.out
    assert "Prompt violates policy" in captured.out
    assert "->" in captured.out
    assert exc.remediation_hint in captured.out


def test_handle_gflow_error_without_remediation_hint(capsys: pytest.CaptureFixture[str]) -> None:
    from gflow_cli._cli_helpers import _handle_gflow_error
    from gflow_cli.errors import GFlowError

    exc = GFlowError("No remediation", remediation_hint="")
    code = _handle_gflow_error(exc, cli_command="test")
    captured = capsys.readouterr()
    assert code == 1
    assert "Error" in captured.out
    assert "No remediation" in captured.out
    assert "->" not in captured.out


def test_run_with_handlers_lets_usage_errors_exit_2() -> None:
    """An unknown ``--tool`` found inside a generation command is a usage error (exit 2),
    not an unexpected one (exit 1)."""
    import click
    from click.testing import CliRunner

    from gflow_cli._cli_helpers import run_with_handlers

    async def _unknown_tool() -> None:
        raise click.UsageError("tool 'nope' is not registered")

    @click.command()
    def cmd() -> None:
        run_with_handlers(_unknown_tool, cli_command="image t2i")

    result = CliRunner().invoke(cmd, [])
    assert result.exit_code == 2, result.output
    assert "tool 'nope' is not registered" in result.output


def test_apply_tool_option_warns_specifically_when_reply_is_truncated(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from gflow_cli import _cli_helpers
    from gflow_cli.tools.expander import TRUNCATED_OUTPUT, ExpansionResult

    monkeypatch.setattr(
        _cli_helpers,
        "apply_tool",
        lambda spec, prompt, options, **kwargs: ExpansionResult(
            prompt, prompt, False, TRUNCATED_OUTPUT
        ),
    )
    monkeypatch.setattr(_cli_helpers, "_tool_skip_notified", False)
    warnings: list[dict[str, str]] = []

    sent, original, applied = _cli_helpers.apply_tool_option(
        "story premise", ("storyboard",), category="video", quiet=False, warning_sink=warnings
    )

    assert sent == "story premise"
    assert original is None
    assert applied is not None and applied.outcome == "truncated"  # on record, not applied (#2237)
    assert warnings[0]["type"] == "prompt_tool_fallback"
    assert "token limit" in warnings[0]["message"]
    assert "finish_reason=length" in warnings[0]["message"]
    err = " ".join(capsys.readouterr().err.split())
    assert "cut off at the token limit" in err
    assert "finish_reason=length" in err


def test_truncation_warning_names_the_tools_own_model_pin(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A tool's pin wins over GFLOW_CLI_LLM_MODEL, so the advice names the pin."""
    from gflow_cli import _cli_helpers
    from gflow_cli.tools.expander import TRUNCATED_OUTPUT, ExpansionResult
    from gflow_cli.tools.registry import get_tool

    base = get_tool("storyboard")
    pinned = base.model_copy(
        update={"config": base.config.model_copy(update={"model": "pinned-reasoner"})}
    )
    monkeypatch.setattr(_cli_helpers, "resolve_tool_specs", lambda specs, category: [(pinned, {})])
    monkeypatch.setattr(
        _cli_helpers,
        "apply_tool",
        lambda spec, prompt, options, **kwargs: ExpansionResult(
            prompt, prompt, False, TRUNCATED_OUTPUT
        ),
    )
    monkeypatch.setattr(_cli_helpers, "_tool_skip_notified", False)

    _cli_helpers.apply_tool_option("story", ("storyboard",), category="video", quiet=False)

    err = " ".join(capsys.readouterr().err.split())
    assert "pinned-reasoner" in err
    assert "GFLOW_CLI_LLM_MODEL" not in err


@pytest.fixture
def broken_user_tool_file():
    """A malformed ``<home>/tools/*.toml``; the registry is reset around the test."""
    from gflow_cli.config import get_settings
    from gflow_cli.tools.registry import reset_registry

    tools_dir = get_settings().user_tools_dir()
    tools_dir.mkdir(parents=True, exist_ok=True)
    (tools_dir / "broken.toml").write_text("this is = not valid = toml", encoding="utf-8")
    reset_registry()
    yield
    reset_registry()


@pytest.mark.usefixtures("broken_user_tool_file")
def test_a_malformed_user_tool_file_is_a_configuration_error_not_a_usage_error() -> None:
    """The tool name is valid; the fault is the user's tool file, so exit 11 (#1844)."""
    from gflow_cli._cli_helpers import apply_tool_option
    from gflow_cli.errors import ConfigurationError

    with pytest.raises(ConfigurationError):
        apply_tool_option("cat", ("creative-director",), category="image", quiet=True)


@pytest.mark.usefixtures("broken_user_tool_file")
def test_image_t2i_exits_11_on_a_malformed_user_tool_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``--tool`` callback finds it while Click parses, before any command body can catch
    it, and exits 11 (#1844)."""
    from click.testing import CliRunner

    from gflow_cli.cli import main

    resolve_profile = Mock(side_effect=AssertionError("generation setup started"))
    monkeypatch.setattr("gflow_cli.cli_image._resolve_profile", resolve_profile)
    result = CliRunner().invoke(main, ["image", "t2i", "chase", "--tool", "storyboard:panels=4"])
    resolve_profile.assert_not_called()
    assert result.exit_code == 11, result.output
    assert "malformed TOML" in result.output


@pytest.mark.usefixtures("broken_user_tool_file")
@pytest.mark.parametrize(
    "args",
    [
        ["video", "i2v", "{frame}", "a tram", "--tool", "creative-director"],
        ["image", "t2i", "one", "two", "--tool", "creative-director"],
        ["video", "t2v", "a tram", "--tool", "creative-director"],
    ],
    ids=["video-i2v", "image-t2i-multi", "video-t2v"],
)
def test_any_tool_spec_exits_11_on_a_malformed_user_tool_file(
    tmp_path: Path, args: list[str]
) -> None:
    """Without ``panels`` too: the file is checked while the options are parsed, before a body
    that applies tools outside ``run_with_handlers`` can let the error escape as exit 1."""
    from click.testing import CliRunner

    from gflow_cli.cli import main

    frame = tmp_path / "f.png"
    frame.write_bytes(b"PNG")  # existence is all click.Path checks
    argv = [a.replace("{frame}", str(frame)) for a in args]
    result = CliRunner().invoke(main, argv)
    assert result.exit_code == 11, result.output
    assert "malformed TOML" in result.output


@pytest.mark.usefixtures("broken_user_tool_file")
def test_image_t2i_json_reports_a_malformed_user_tool_file_as_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from click.testing import CliRunner

    from gflow_cli.cli import main

    resolve_profile = Mock(side_effect=AssertionError("generation setup started"))
    monkeypatch.setattr("gflow_cli.cli_image._resolve_profile", resolve_profile)
    result = CliRunner().invoke(
        main, ["image", "t2i", "chase", "--json", "--tool", "storyboard:panels=4"]
    )
    assert result.exit_code == 11, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "fail"
    assert payload["error"]["type"] == "https://gflow-cli.dev/errors/configuration"


@pytest.mark.usefixtures("broken_user_tool_file")
def test_tab_completion_skips_the_tool_file_check() -> None:
    """Click runs option callbacks while completing; a check there would print into the
    shell's completion output."""
    import click

    from gflow_cli._cli_helpers import _preflight_tool_specs
    from gflow_cli.cli import main

    ctx = click.Context(main, resilient_parsing=True)
    param = click.Option(["--tool"], multiple=True)
    specs = ("creative-director",)
    assert _preflight_tool_specs(ctx, param, specs, category="image") == specs


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["image", "t2i", "chase", "--tool", "nosuch"], "unknown tool 'nosuch'"),
        (["image", "t2i", "chase", "--tool", "storyboard:nope=1"], "unknown option(s)"),
        (
            ["video", "t2v", "a tram", "--tool", "creative-director:style=cinema"],
            "unknown video style 'cinema'",
        ),
    ],
    ids=["unknown-tool", "unknown-option", "image-style-on-video"],
)
def test_a_bad_tool_spec_is_refused_while_parsing(
    monkeypatch: pytest.MonkeyPatch, args: list[str], message: str
) -> None:
    """#1846: refused before the command body resolves a profile or starts a browser."""
    from click.testing import CliRunner

    from gflow_cli.cli import main

    for module in ("gflow_cli.cli_image", "gflow_cli.cli_video"):
        monkeypatch.setattr(
            f"{module}._resolve_profile", Mock(side_effect=AssertionError("setup started"))
        )
    result = CliRunner().invoke(main, args)
    assert result.exit_code == 2, result.output
    assert message in result.output
    assert "Configuration error:" not in result.output


def test_a_valid_tool_spec_passes_the_parse_time_check() -> None:
    import click

    from gflow_cli._cli_helpers import tool_option

    @click.command()
    @tool_option("image")
    def cmd(tool_specs: tuple[str, ...]) -> None:
        click.echo(",".join(tool_specs))

    from click.testing import CliRunner

    result = CliRunner().invoke(cmd, ["--tool", "creative-director:style=cinema"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "creative-director:style=cinema"


@pytest.mark.parametrize("fmt", [["--json"], ["-o", "json"]], ids=["json", "output-json"])
def test_a_bad_tool_spec_is_a_json_bad_parameter_under_json(
    monkeypatch: pytest.MonkeyPatch, fmt: list[str]
) -> None:
    """The body used to refuse it inside ``json_usage_errors``; the parse-time check keeps that."""
    import json

    from click.testing import CliRunner

    from gflow_cli.cli import main

    monkeypatch.setattr(
        "gflow_cli.cli_video._resolve_profile", Mock(side_effect=AssertionError("setup started"))
    )
    result = CliRunner().invoke(main, ["video", "t2v", "a tram", *fmt, "--tool", "nosuch"])
    assert result.exit_code == 2, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "fail"
    assert payload["error"]["type"].endswith("/bad-parameter")
    assert "unknown tool 'nosuch'" in payload["error"]["detail"]
    assert "Configuration error:" not in payload["error"]["detail"]


@pytest.mark.usefixtures("broken_user_tool_file")
def test_malformed_tool_file_remediation_names_tool_file_not_config_list() -> None:
    """#1850: exit-11 hint points at the tool file, not `.env` settings."""
    import json

    from click.testing import CliRunner

    from gflow_cli.cli import main

    res = CliRunner().invoke(
        main, ["image", "t2i", "chase", "--json", "--tool", "storyboard:panels=4"]
    )
    assert res.exit_code == 11, res.output
    payload = json.loads(res.stdout)
    hint = payload["error"]["remediation_hint"]
    assert "broken.toml" in hint
    assert "gflow config list --show-origin" not in hint


@pytest.mark.usefixtures("broken_user_tool_file")
def test_a_broken_tool_file_wins_over_an_unknown_tool_name() -> None:
    """#1850: the registry check runs before any spec is looked up, so a broken user tool
    file is a ConfigurationError (exit 11), never a usage error about the name."""
    from gflow_cli._cli_helpers import resolve_tool_specs
    from gflow_cli.errors import ConfigurationError

    with pytest.raises(ConfigurationError, match="broken"):
        resolve_tool_specs(("nosuch",), category="video")


def test_video_chain_dry_run_refuses_bad_tool_while_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1850: `video chain --dry-run` checks `--tool` during Click option parsing (exit 2)."""
    from click.testing import CliRunner

    from gflow_cli.cli import main

    manifest = tmp_path / "chain.toml"
    manifest.write_text('title = "c"\n[[links]]\nprompt = "a tram"\n', encoding="utf-8")
    monkeypatch.setattr(
        "gflow_cli.cli_video._resolve_profile",
        Mock(side_effect=AssertionError("setup started")),
    )
    res = CliRunner().invoke(
        main, ["video", "chain", str(manifest), "--dry-run", "--tool", "nosuch"]
    )
    assert res.exit_code == 2, res.output
    assert "unknown tool 'nosuch'" in res.output
    assert "Configuration error:" not in res.output


def _tool_replies(monkeypatch: pytest.MonkeyPatch, *replies: tuple[str | None, str | None]) -> None:
    """Make each ``--tool`` call answer in turn: ``(new text or None, failure reason)``."""
    from gflow_cli import _cli_helpers
    from gflow_cli.tools.expander import ExpansionResult

    queue = iter(replies)

    def apply(spec: object, prompt: str, options: object, **_kwargs: object) -> ExpansionResult:
        text, reason = next(queue)
        return ExpansionResult(prompt, text or prompt, text is not None, reason)

    monkeypatch.setattr(_cli_helpers, "apply_tool", apply)


@pytest.mark.parametrize(
    ("replies", "sent", "original", "steps"),
    [
        (
            [("first", None), ("second", None)],
            "second",
            "cat",
            [("applied", "first"), ("applied", "second")],
        ),
        (
            [("first", None), (None, "timeout")],
            "first",
            "cat",
            [("applied", "first"), ("skipped", None)],
        ),
        (
            [(None, "timeout"), ("second", None)],
            "second",
            "cat",
            [("skipped", None), ("applied", "second")],
        ),
        ([(None, "timeout"), (None, "timeout")], "cat", None, [("skipped", None)] * 2),
    ],
)
def test_apply_tool_option_keeps_every_step_in_order(
    monkeypatch: pytest.MonkeyPatch,
    replies: list[tuple[str | None, str | None]],
    sent: str,
    original: str | None,
    steps: list[tuple[str, str | None]],
) -> None:
    """A chain keeps each step's text, and a tool that failed is still on record (#2237)."""
    from gflow_cli import _cli_helpers

    _tool_replies(monkeypatch, *replies)
    got_sent, got_original, tool = _cli_helpers.apply_tool_option(
        "cat",
        ("creative-director:style=cinema", "creative-director:style=product"),
        category="image",
        quiet=True,
    )

    assert (got_sent, got_original) == (sent, original)
    assert tool is not None
    assert [(s.outcome, s.text) for s in tool.steps()] == steps
    assert [s.params_dict() for s in tool.steps()] == [{"style": "cinema"}, {"style": "product"}]


def test_apply_tool_option_records_a_truncated_reply_as_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli import _cli_helpers
    from gflow_cli.tools.expander import TRUNCATED_OUTPUT

    _tool_replies(monkeypatch, (None, TRUNCATED_OUTPUT))
    _, _, tool = _cli_helpers.apply_tool_option(
        "cat", ("creative-director",), category="image", quiet=True
    )
    assert tool is not None and [s.outcome for s in tool.steps()] == ["truncated"]
