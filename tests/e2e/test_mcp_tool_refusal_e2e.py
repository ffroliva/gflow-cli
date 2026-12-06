# SPDX-License-Identifier: MIT
"""An unknown prompt tool is refused by a real stdio server before any task is queued, and the
gflow_list_tools it points to lists the valid options and styles (#1831).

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
    ("tool", "item", "says"),
    [
        (tool, {"name": "no-such-tool"}, "gflow_list_tools")
        for tool in ("gflow_generate_image", "gflow_generate_video", "gflow_edit_video")
    ]
    # #1841: a value with a comma would reach the tool split into another option.
    + [
        (
            "gflow_generate_image",
            {"name": "creative-director", "options": {"style": "cinema", "mood": "dark, rainy"}},
            "cannot contain ','",
        )
    ],
)
async def test_stdio_refuses_an_unknown_prompt_tool_before_queueing(
    tool: str, item: dict[str, object], says: str, tmp_path: Path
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
                "tools": [item],
                **extra,
            },
        )
        # The refusal points at gflow_list_tools, which lists the valid options and styles.
        listing = await session.call_tool("gflow_list_tools", {})

    assert result.is_error
    payload = result.structured_content
    assert payload is not None
    assert payload["status"] == "invalid_tools"
    error = payload["error"]
    assert error["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert (error["charged"], error["next_action"]) == ("no", "fix_input")
    assert "no-such-tool" not in str(payload) and "rainy" not in str(payload)
    assert says in error["detail"]
    assert listing.structured_content is not None
    tools = {t["name"]: t for t in listing.structured_content["tools"]}
    assert "style" in tools["creative-director"]["options"]
    assert {"name": "cinema", "category": "image"} in tools["creative-director"]["styles"]
    # #1845: an agent can tell the tool needs an LLM endpoint before relying on it.
    assert tools["creative-director"]["requires_env"] == ["GFLOW_CLI_LLM_API_KEY"]
