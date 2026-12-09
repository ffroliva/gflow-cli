from __future__ import annotations

from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main


def test_tools_list_shows_creative_director() -> None:
    result = CliRunner().invoke(main, ["tools", "list"], catch_exceptions=False)
    assert result.exit_code == 0
    assert "creative-director" in result.output


def test_tools_show_lists_styles() -> None:
    result = CliRunner().invoke(
        main, ["tools", "show", "creative-director"], catch_exceptions=False
    )
    assert result.exit_code == 0
    assert "cinema" in result.output.lower()


def test_tools_run_forwards_storyboard_panels(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.tools.expander import ExpansionResult

    apply = Mock(return_value=ExpansionResult("chase", "expanded", True))
    monkeypatch.setattr("gflow_cli.cli_tools.apply_tool", apply)
    result = CliRunner().invoke(main, ["tools", "run", "storyboard", "chase", "--panels", "6"])
    assert result.exit_code == 0, result.output
    assert apply.call_args.args[1:] == ("chase", {"panels": "6"})


@pytest.mark.parametrize(
    ("tool", "count", "message"),
    [
        ("storyboard", "0", "1<=x<=20"),
        ("storyboard", "21", "1<=x<=20"),
        ("creative-director", "6", "does not support"),
    ],
)
def test_tools_run_rejects_panels_before_expansion(
    monkeypatch: pytest.MonkeyPatch, tool: str, count: str, message: str
) -> None:
    apply = Mock()
    monkeypatch.setattr("gflow_cli.cli_tools.apply_tool", apply)
    result = CliRunner().invoke(main, ["tools", "run", tool, "chase", "--panels", count])
    assert result.exit_code == 2, result.output
    assert "panels" in result.output and message in result.output
    apply.assert_not_called()


def test_tools_run_json_when_unconfigured_fails(
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: object,  # noqa: ARG001 — configures structlog LogCapture before invoke
) -> None:
    for _var in ("GFLOW_CLI_LLM_API_KEY", "GFLOW_CLI_LLM_BASE_URL", "GFLOW_CLI_LLM_MODEL"):
        monkeypatch.delenv(_var, raising=False)
    # Isolate from any developer `.env` (issue #264): `delenv` only clears the
    # process env, but Settings re-reads the values from a CWD/home `.env` on the
    # next build — so on a machine that configures the prompt tools in `.env`
    # the tool WOULD expand and this "unconfigured" assertion fails. Neutralize
    # the dotenv sources so the deleted env vars actually mean "unconfigured".
    monkeypatch.setattr("gflow_cli.config._env_files", tuple)
    # Prevent main() from overriding the LogCapture structlog config with a
    # PrintLogger that would route the "no key" warning into result.output.
    monkeypatch.setattr("gflow_cli.cli.configure_logging", lambda *_a, **_kw: None)
    from gflow_cli.config import reset_settings

    reset_settings()
    result = CliRunner().invoke(
        main,
        ["tools", "run", "creative-director", "cat in space", "-o", "json"],
    )
    assert result.exit_code == 11
    import json

    payload = json.loads(result.output)
    assert payload["status"] == "fail"
    assert payload["error"]["class"] == "ConfigurationError"
    assert payload["error"]["exit_code"] == 11
    assert "GFLOW_CLI_LLM_API_KEY" in payload["error"]["remediation_hint"]
    assert "Traceback" not in result.output


def test_tools_run_unconfigured_text_is_a_single_error_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.tools.expander import ExpansionResult

    monkeypatch.setattr(
        "gflow_cli.cli_tools.apply_tool",
        lambda spec, prompt, options: ExpansionResult(
            prompt, prompt, False, "prompt-tool LLM is not configured"
        ),
    )
    result = CliRunner().invoke(main, ["tools", "run", "creative-director", "a lighthouse at dusk"])
    assert result.exit_code == 11
    assert "Configuration error" in result.output.splitlines()[0]
    assert "Traceback" not in result.output


def test_tools_run_network_failure_keeps_network_exit_code(
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: object,  # noqa: ARG001 — captures structured events away from stdout
) -> None:
    from gflow_cli.tools.expander import ExpansionResult

    monkeypatch.setattr(
        "gflow_cli.cli_tools.apply_tool",
        lambda spec, prompt, options: ExpansionResult(
            prompt, prompt, False, "prompt-tool LLM request failed"
        ),
    )
    monkeypatch.setattr("gflow_cli.cli.configure_logging", lambda *_a, **_kw: None)
    result = CliRunner().invoke(
        main,
        [
            "tools",
            "run",
            "creative-director",
            "a lighthouse at dusk",
            "-o",
            "json",
        ],
    )
    assert result.exit_code == 6
    import json

    payload = json.loads(result.output)
    assert payload["error"]["class"] == "NetworkError"
    assert payload["error"]["exit_code"] == 6
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    ("status", "next_action"),
    [(401, "fix_input"), (400, "fix_input"), (503, "retry"), (429, "retry"), (None, "retry")],
)
def test_tools_run_failure_is_never_charged_and_names_the_right_next_action(
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: object,  # noqa: ARG001 — captures structured events away from stdout
    status: int | None,
    next_action: str,
) -> None:
    import json

    from gflow_cli.tools.expander import ExpansionResult

    monkeypatch.setattr(
        "gflow_cli.cli_tools.apply_tool",
        lambda spec, prompt, options: ExpansionResult(
            prompt, prompt, False, "prompt-tool LLM request failed", failure_status=status
        ),
    )
    monkeypatch.setattr("gflow_cli.cli.configure_logging", lambda *_a, **_kw: None)
    result = CliRunner().invoke(
        main, ["tools", "run", "creative-director", "a lighthouse", "-o", "json"]
    )

    assert result.exit_code == 6
    error = json.loads(result.output)["error"]
    assert error["charged"] == "no"
    assert error["next_action"] == next_action
    assert error["retryable"] is (next_action == "retry")


@pytest.mark.parametrize(
    ("status", "reason", "names_endpoint"),
    [
        (None, "prompt-tool LLM request failed", True),
        (302, "prompt-tool LLM request failed", True),
        (503, "prompt-tool LLM request failed", False),
        (None, "prompt-tool input could not be processed (frame extraction failed)", False),
    ],
)
def test_tools_run_unreachable_endpoint_remediation_names_the_base_url(
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: object,  # noqa: ARG001 — captures structured events away from stdout
    status: int | None,
    reason: str,
    names_endpoint: bool,
) -> None:
    import json

    from gflow_cli.tools.expander import ExpansionResult

    monkeypatch.setattr(
        "gflow_cli.cli_tools.apply_tool",
        lambda spec, prompt, options: ExpansionResult(
            prompt, prompt, False, reason, failure_status=status
        ),
    )
    monkeypatch.setattr("gflow_cli.cli.configure_logging", lambda *_a, **_kw: None)
    result = CliRunner().invoke(
        main, ["tools", "run", "creative-director", "a lighthouse", "-o", "json"]
    )

    assert result.exit_code == 6
    error = json.loads(result.output)["error"]
    assert ("GFLOW_CLI_LLM_BASE_URL" in error["remediation_hint"]) is names_endpoint


def test_tools_run_truncated_reply_fails_with_fix_input_and_non_unreachable_hint(
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: object,  # noqa: ARG001 — captures structured events away from stdout
) -> None:
    import json

    from gflow_cli.tools.expander import TRUNCATED_OUTPUT, ExpansionResult

    monkeypatch.setattr(
        "gflow_cli.cli_tools.apply_tool",
        lambda spec, prompt, options: ExpansionResult(prompt, prompt, False, TRUNCATED_OUTPUT),
    )
    monkeypatch.setattr("gflow_cli.cli.configure_logging", lambda *_a, **_kw: None)
    result = CliRunner().invoke(
        main, ["tools", "run", "storyboard", "chase", "--panels", "6", "-o", "json"]
    )

    assert result.exit_code == 6
    error = json.loads(result.output)["error"]
    assert error["class"] == "NetworkError"
    assert error["charged"] == "no"
    assert error["next_action"] == "fix_input"
    assert error["retryable"] is False
    assert "finish_reason=length" in error["detail"]
    assert "GFLOW_CLI_LLM_MODEL" in error["remediation_hint"]
    assert "reachable OpenAI-compatible endpoint" not in error["remediation_hint"]


@pytest.mark.parametrize(
    ("args", "suggests_panels"),
    [
        (["storyboard", "chase", "--panels", "6"], True),
        (["creative-director", "a fox"], False),
    ],
)
def test_tools_run_truncated_hint_suggests_fewer_panels_only_for_tools_with_panels(
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: object,  # noqa: ARG001 — captures structured events away from stdout
    args: list[str],
    suggests_panels: bool,
) -> None:
    import json

    from gflow_cli.tools.expander import TRUNCATED_OUTPUT, ExpansionResult

    monkeypatch.setattr(
        "gflow_cli.cli_tools.apply_tool",
        lambda spec, prompt, options: ExpansionResult(prompt, prompt, False, TRUNCATED_OUTPUT),
    )
    monkeypatch.setattr("gflow_cli.cli.configure_logging", lambda *_a, **_kw: None)
    result = CliRunner().invoke(main, ["tools", "run", *args, "-o", "json"])

    assert result.exit_code == 6
    hint = json.loads(result.output)["error"]["remediation_hint"]
    assert ("fewer panels" in hint) is suggests_panels


def test_tools_run_truncated_hint_names_the_tools_own_model_pin(
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: object,  # noqa: ARG001 — captures structured events away from stdout
) -> None:
    import json

    from gflow_cli.tools.expander import TRUNCATED_OUTPUT, ExpansionResult
    from gflow_cli.tools.registry import get_tool

    spec = get_tool("creative-director")
    pinned = spec.model_copy(
        update={"config": spec.config.model_copy(update={"model": "pinned-reasoner"})}
    )
    monkeypatch.setattr("gflow_cli.cli_tools.get_tool", lambda _name: pinned)
    monkeypatch.setattr(
        "gflow_cli.cli_tools.apply_tool",
        lambda spec, prompt, options: ExpansionResult(prompt, prompt, False, TRUNCATED_OUTPUT),
    )
    monkeypatch.setattr("gflow_cli.cli.configure_logging", lambda *_a, **_kw: None)
    result = CliRunner().invoke(main, ["tools", "run", "creative-director", "a fox", "-o", "json"])

    assert result.exit_code == 6
    hint = json.loads(result.output)["error"]["remediation_hint"]
    assert "pinned-reasoner" in hint
    assert "GFLOW_CLI_LLM_MODEL" not in hint
