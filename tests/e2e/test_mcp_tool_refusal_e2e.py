# SPDX-License-Identifier: MIT
"""An unknown prompt tool is refused by a real stdio server before any task is queued (#1831).

The server runs from this checkout against a per-test home holding a signed-out profile
directory, so a queued task would go on to open a browser. No browser, no Flow account, no
credits, no network.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

SRC = Path(__file__).resolve().parents[2] / "src"

MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
MAKE_PROFILE = 'from gflow_cli.auth import profile_dir; profile_dir("probe").mkdir(parents=True)'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool", ["gflow_generate_image", "gflow_generate_video", "gflow_edit_video"]
)
async def test_stdio_refuses_an_unknown_prompt_tool_before_queueing(
    tool: str, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    env = {
        "GFLOW_CLI_HOME": str(home),
        "GFLOW_CLI_TELEMETRY": "0",
        "GFLOW_CLI_UPDATE_CHECK": "0",
        "PYTHONUTF8": "1",
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "GFLOW_CLI_OUTPUT_DIR": str(tmp_path / "out"),
        # Both child processes import this checkout, not another editable install.
        "PYTHONPATH": str(SRC),
    }
    (tmp_path / "out").mkdir()
    (tmp_path / "in.mp4").write_bytes(MP4)
    extra = {"source": str(tmp_path / "in.mp4")} if tool == "gflow_edit_video" else {}
    subprocess.run([sys.executable, "-c", MAKE_PROFILE], env=env, check=True, timeout=60)
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "gflow_cli", "mcp", "run"], cwd=tmp_path, env=env
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        result = await session.call_tool(
            tool,
            {
                "prompt": "a cat",
                "profile": "probe",
                "wait": False,  # a regression returns "queued" at once instead of hanging
                "tools": [{"name": "no-such-tool"}],
                **extra,
            },
        )

    assert result.is_error
    payload = result.structured_content
    assert payload is not None
    assert payload["status"] == "invalid_tools"
    error = payload["error"]
    assert error["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert (error["charged"], error["next_action"]) == ("no", "fix_input")
    assert "no-such-tool" not in str(payload)


@pytest.mark.asyncio
async def test_stdio_list_tools_names_the_valid_options_and_styles(tmp_path: Path) -> None:
    """The refusal points at gflow_list_tools; over a real stdio server it lists each tool's
    option keys and styles, so an agent can correct its tools item (#1831)."""
    env = {
        "GFLOW_CLI_HOME": str(tmp_path / "home"),
        "GFLOW_CLI_TELEMETRY": "0",
        "GFLOW_CLI_UPDATE_CHECK": "0",
        "PYTHONUTF8": "1",
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "PYTHONPATH": str(SRC),
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "gflow_cli", "mcp", "run"], cwd=tmp_path, env=env
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        result = await session.call_tool("gflow_list_tools", {})

    assert not result.is_error
    assert result.structured_content is not None
    tools = {t["name"]: t for t in result.structured_content["tools"]}
    assert "style" in tools["creative-director"]["options"]
    assert {"name": "cinema", "category": "image"} in tools["creative-director"]["styles"]
    assert tools["storyboard"]["options"] == ["panels"]
