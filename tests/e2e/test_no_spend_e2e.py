# SPDX-License-Identifier: MIT
"""Exercise the no-spend image upscale guard through a real stdio server."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@pytest.mark.e2e
@pytest.mark.e2e_auth
@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["dotenv", "flag"])
async def test_stdio_no_spend_refuses_4k_without_a_profile(tmp_path: Path, source: str) -> None:
    (tmp_path / ".env").write_text(
        f"GFLOW_MCP_NO_SPEND={int(source == 'dotenv')}\n", encoding="utf-8"
    )
    args = ["-m", "gflow_cli", "mcp", "run"]
    if source == "flag":
        args.append("--no-spend")
    params = StdioServerParameters(
        command=sys.executable,
        args=args,
        cwd=tmp_path,
        env={"GFLOW_CLI_HOME": str(tmp_path), "GFLOW_CLI_TELEMETRY": "0"},
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        names = {tool.name for tool in (await session.list_tools()).tools}
        assert "gflow_list_projects" in names
        assert "gflow_generate_image" not in names
        assert "gflow_generate_video" not in names
        result = await session.call_tool(
            "gflow_upscale_image",
            {"media_id": "3a56bb5e-92a2-44f4-9992-3c6a9bf0cd14", "scale": "4K"},
        )
        assert result.is_error
        assert result.structured_content is not None
        error = result.structured_content["error"]
        assert error["type"] == "https://gflow-cli.dev/errors/configuration"
        assert "no-spend" in error["detail"]
        assert error["charged"] == "no"
