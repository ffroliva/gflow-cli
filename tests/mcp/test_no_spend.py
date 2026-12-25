# SPDX-License-Identifier: MIT
"""#496: --no-spend registration-time gating of credit-spending tools.

Under no-spend the generate tools are never registered — invisible in
``tools/list`` beats refused at call time: no wasted calls, no refusal path
for prompt injection to probe, no reliance on the model honoring an error.
Both generate tools are gated: image generation is only *empirically* free,
and no-spend must be a hard guarantee.
"""

from __future__ import annotations

from unittest.mock import Mock

import pytest


@pytest.fixture
def registered_server(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory):
    # Ambient env must not pre-strip the tools during fixture setup — a shell
    # with GFLOW_MCP_NO_SPEND exported (the dogfooding the docs advertise)
    # would otherwise break all three tests (post-merge review). Since #1700 a
    # .env is read too, so leave the developer's checkout and its .env behind.
    monkeypatch.delenv("GFLOW_MCP_NO_SPEND", raising=False)
    monkeypatch.chdir(tmp_path_factory.mktemp("no_dotenv"))
    from gflow_cli.config import reset_settings

    reset_settings()
    from gflow_cli.mcp import server as server_mod

    server_mod._register_surfaces()
    mgr = server_mod.server._tool_manager
    # Save the exact Tool objects so restore keeps registration metadata
    # (descriptions) intact for the rest of the session-wide registry.
    saved = {n: mgr.get_tool(n) for n in server_mod._SPEND_TOOLS}
    saved_instructions = server_mod.server._lowlevel_server.instructions
    yield server_mod
    for name, tool in saved.items():
        if tool is not None and mgr.get_tool(name) is None:
            mgr._tools[name] = tool
    server_mod.server._lowlevel_server.instructions = saved_instructions


def _tool_names(server_mod) -> set[str]:
    return set(server_mod.server._tool_manager._tools.keys())


def test_default_mode_keeps_generate_tools(
    registered_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GFLOW_MCP_NO_SPEND", raising=False)
    registered_server._apply_no_spend_policy()
    names = _tool_names(registered_server)
    assert "gflow_generate_image" in names
    assert "gflow_generate_video" in names
    assert "gflow_extend_video" in names
    assert "gflow_edit_video" in names


def test_no_spend_removes_both_generate_tools(
    registered_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_MCP_NO_SPEND", "1")
    registered_server._apply_no_spend_policy()
    names = _tool_names(registered_server)
    assert "gflow_generate_image" not in names
    assert "gflow_generate_video" not in names
    assert "gflow_extend_video" not in names
    assert "gflow_edit_video" not in names
    # Read-only surfaces stay available.
    assert "gflow_list_projects" in names
    assert "gflow_list_tools" in names
    assert "gflow_list_models" in names
    assert "gflow_video_assemble" in names
    assert "gflow_narrate" in names
    assert "gflow_voice_tts" in names
    assert "gflow_upscale_image" in names


@pytest.mark.asyncio
async def test_no_spend_refuses_elevenlabs_tts_before_filesystem(
    registered_server, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_MCP_NO_SPEND", "1")
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    registered_server._apply_no_spend_policy()

    server = registered_server.server
    result = await server.call_tool(
        "gflow_voice_tts",
        {
            "text": "hello",
            "out_file": "nested/voice.mp3",
            "provider": "elevenlabs",
            "voice": "voice123",
            "max_credits": 10,
        },
    )
    assert result.is_error is True
    assert result.structured_content["status"] == "error"
    error = result.structured_content["error"]
    assert error["status"] == 403
    assert error["charged"] == "no"
    assert not (tmp_path / "nested").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("scale", ["4k", "4K", " 4K "])
async def test_no_spend_refuses_4k_before_profile_client_or_queue(
    registered_server, monkeypatch: pytest.MonkeyPatch, scale: str
) -> None:
    from gflow_cli.mcp import tools

    monkeypatch.setenv("GFLOW_MCP_NO_SPEND", "1")
    registered_server._apply_no_spend_policy()
    side_effects = Mock(side_effect=AssertionError("4K reached profile, client or queue"))
    for name in (
        "_resolve_and_validate_profile",
        "_profile_lock",
        "FlowApiClient",
        "QueueRepository",
    ):
        monkeypatch.setattr(tools, name, side_effects)

    server = registered_server.server
    result = await server.call_tool(
        "gflow_upscale_image", {"media_id": "3a56bb5e-92a2-44f4-9992-3c6a9bf0cd14", "scale": scale}
    )
    side_effects.assert_not_called()
    assert result.is_error is True
    assert result.structured_content["status"] == "error"
    error = result.structured_content["error"]
    assert error["type"] == "https://gflow-cli.dev/errors/configuration"
    assert error["status"] == 403
    assert error["charged"] == "no"
    assert error["next_action"] == "fix_input"
    assert error["retryable"] is False
    assert "2k" in error["remediation_hint"]
    # 4K needs a server started without --no-spend; a bare "use 2k" reads as a retry.
    assert "without --no-spend" in error["remediation_hint"]
    assert error["docs"] == "gflow://docs/configuration"
    assert await server.read_resource(error["docs"])


@pytest.mark.parametrize("value", ["0", "false", ""])
def test_falsy_env_values_do_not_gate(
    registered_server, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("GFLOW_MCP_NO_SPEND", value)
    registered_server._apply_no_spend_policy()
    assert "gflow_generate_image" in _tool_names(registered_server)


@pytest.mark.asyncio
async def test_guide_matches_no_spend_registry(
    registered_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent guide may only name registered tools (#495 rule): under
    no-spend it must not instruct agents to call the absent generate tools."""
    from gflow_cli.mcp.resources import mcp_guide

    monkeypatch.setenv("GFLOW_MCP_NO_SPEND", "1")
    registered_server._apply_no_spend_policy()
    guide = await mcp_guide()
    assert "NO-SPEND" in guide
    assert "### gflow_generate_image" not in guide
    assert "### gflow_generate_video" not in guide
    assert "### gflow_extend_video" not in guide
    assert "gflow_auth_status" in guide
    assert "NO-SPEND mode" in (registered_server.server.instructions or "")


@pytest.mark.asyncio
async def test_the_no_spend_guide_names_every_removed_tool(
    registered_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp.resources import mcp_guide

    monkeypatch.setenv("GFLOW_MCP_NO_SPEND", "1")
    registered_server._apply_no_spend_policy()
    guide = await mcp_guide()
    missing = [name for name in registered_server._SPEND_TOOLS if f"`{name}`" not in guide]
    assert missing == []


@pytest.mark.asyncio
async def test_list_models_returns_the_cli_catalog() -> None:
    """#883, in process: the live-serve smoke covers the wire, this covers the body."""
    from gflow_cli.cli_models import build_catalog
    from gflow_cli.mcp.tools import gflow_list_models

    assert await gflow_list_models() == build_catalog()


# --- #1700: a .env file enables no-spend like the process environment -------------------


def _dotenv(path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(line + "\n", encoding="utf-8")


@pytest.mark.parametrize("where", ["cwd", "home"])
def test_dotenv_enables_no_spend(
    registered_server, monkeypatch: pytest.MonkeyPatch, tmp_path, where: str
) -> None:
    import os
    from pathlib import Path

    from gflow_cli.config import reset_settings

    monkeypatch.chdir(tmp_path)
    home = Path(os.environ["GFLOW_CLI_HOME"])
    _dotenv((tmp_path if where == "cwd" else home) / ".env", "GFLOW_MCP_NO_SPEND=1")
    reset_settings()

    assert registered_server.no_spend_active() is True
    registered_server._apply_no_spend_policy()
    assert "gflow_generate_video" not in _tool_names(registered_server)


@pytest.mark.parametrize("env", ["0", ""])
def test_process_environment_wins_over_dotenv(
    registered_server, monkeypatch: pytest.MonkeyPatch, tmp_path, env: str
) -> None:
    """As for every setting, a set variable wins over .env, and empty is in the falsy set."""
    from gflow_cli.config import reset_settings

    monkeypatch.chdir(tmp_path)
    _dotenv(tmp_path / ".env", "GFLOW_MCP_NO_SPEND=1")
    monkeypatch.setenv("GFLOW_MCP_NO_SPEND", env)
    reset_settings()

    assert registered_server.no_spend_active() is False


def test_working_directory_dotenv_wins_over_the_home_one(
    registered_server, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Pinned because it fails toward spending: a project .env can switch off the home guard."""
    import os
    from pathlib import Path

    from gflow_cli.config import reset_settings

    monkeypatch.chdir(tmp_path)
    _dotenv(Path(os.environ["GFLOW_CLI_HOME"]) / ".env", "GFLOW_MCP_NO_SPEND=1")
    _dotenv(tmp_path / ".env", "GFLOW_MCP_NO_SPEND=0")
    reset_settings()

    assert registered_server.no_spend_active() is False


def test_falsy_dotenv_value_does_not_gate(
    registered_server, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from gflow_cli.config import reset_settings

    monkeypatch.chdir(tmp_path)
    _dotenv(tmp_path / ".env", "GFLOW_MCP_NO_SPEND=Off")
    reset_settings()

    assert registered_server.no_spend_active() is False


@pytest.mark.parametrize(("dotenv", "announced"), [("GFLOW_MCP_NO_SPEND=1", True), ("", False)])
def test_startup_line_states_no_spend_whatever_its_source(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys, dotenv: str, announced: bool
) -> None:
    """#1700: a server put in no-spend mode by .env says so, like one started with the flag."""
    from gflow_cli.cli import _activate_no_spend
    from gflow_cli.config import reset_settings

    monkeypatch.delenv("GFLOW_MCP_NO_SPEND", raising=False)
    monkeypatch.chdir(tmp_path)
    _dotenv(tmp_path / ".env", dotenv)
    reset_settings()

    _activate_no_spend(False)

    assert ("no-spend mode" in capsys.readouterr().err) is announced


def test_flag_after_a_warm_settings_cache_still_enables_no_spend(
    registered_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The root command caches settings before `--no-spend` writes the variable, which is
    why the reader checks the process environment first (#1700)."""
    from gflow_cli.cli import _activate_no_spend
    from gflow_cli.config import get_settings

    assert get_settings().mcp_no_spend == ""  # cached, without the flag's value
    # The flag writes os.environ directly; set-then-delete makes monkeypatch remove it at
    # teardown, or later tests on this worker would run with no-spend on.
    monkeypatch.setenv("GFLOW_MCP_NO_SPEND", "0")
    monkeypatch.delenv("GFLOW_MCP_NO_SPEND")
    _activate_no_spend(True)

    assert registered_server.no_spend_active() is True
