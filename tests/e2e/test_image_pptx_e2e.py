"""Installed-wheel CLI and MCP coverage for the local SVG to PowerPoint conversion."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.e2e.conftest import InstalledGFlow
from tests.e2e.test_telemetry_local_e2e import clean_home as _clean_home_fixture  # noqa: F401

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_media]

_SLIDE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900">'
    '<g id="background"><rect width="100%" height="100%" fill="navy"/></g>'
    '<g id="title"><text x="800" y="200" text-anchor="middle" font-size="64"'
    ' fill="hsl(0, 0%, 100%)">Quarterly review</text></g>'
    '<image href="//attacker.invalid/share/logo.png" width="10" height="10"/>'
    "</svg>"
)


@pytest.fixture
def installed_pptx_gflow(request: pytest.FixtureRequest) -> InstalledGFlow:
    """Add the optional [pptx] dependency to the already-installed wheel's venv."""
    installed_gflow = request.getfixturevalue("installed_gflow")
    assert isinstance(installed_gflow, InstalledGFlow)
    result = subprocess.run(
        ["uv", "pip", "install", "--python", str(installed_gflow.python), "python-pptx>=1.0.2"],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, f"installing [pptx] dependencies failed:\n{result.stderr}"
    return installed_gflow


@pytest.mark.asyncio
async def test_installed_cli_and_mcp_convert_svg_to_pptx(
    installed_pptx_gflow: InstalledGFlow,
    request: pytest.FixtureRequest,
    tmp_path: Path,
) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    clean_home_data = request.getfixturevalue("_clean_home_fixture")
    assert isinstance(clean_home_data, tuple)
    _, base_env = clean_home_data
    slide = tmp_path / "slide.svg"
    slide.write_text(_SLIDE, encoding="utf-8")
    broken = tmp_path / "broken.svg"
    broken.write_text("<svg", encoding="utf-8")

    cli_output = tmp_path / "cli.pptx"
    cli = subprocess.run(
        [
            str(installed_pptx_gflow.gflow),
            "image",
            "pptx",
            str(slide),
            "--out-file",
            str(cli_output),
            "--json",
        ],
        cwd=tmp_path,
        env=base_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert cli.returncode == 0, cli.stderr
    cli_result = json.loads(cli.stdout)
    assert cli_result["status"] == "ok"
    assert cli_result["charged"] == "no"
    assert (cli_result["slides"], cli_result["shapes"], cli_result["text_boxes"]) == (1, 1, 1)
    assert cli_result["groups"] == 2
    assert cli_result["skipped_images"] == ["//attacker.invalid/share/logo.png"]
    assert cli_result["degraded"] == {}
    assert cli_output.is_file()

    refused = subprocess.run(
        [str(installed_pptx_gflow.gflow), "image", "pptx", str(broken), "--out-file", "x.pptx"],
        cwd=tmp_path,
        env=base_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert refused.returncode == 1, refused.stderr
    assert not (tmp_path / "x.pptx").exists()

    mcp_output = tmp_path / "mcp-output"
    mcp_output.mkdir()
    env = {**base_env, "GFLOW_CLI_OUTPUT_DIR": str(mcp_output)}
    params = StdioServerParameters(
        command=str(installed_pptx_gflow.gflow),
        args=["mcp", "run", "--no-spend"],
        env=env,
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            available = await session.list_tools()
            assert "gflow_svg_to_pptx" in {tool.name for tool in available.tools}
            result = await session.call_tool(
                "gflow_svg_to_pptx", {"svgs": [str(slide)], "out_file": "deck.pptx"}
            )
            assert not result.is_error
            mcp_result = json.loads(result.content[0].text)
            assert mcp_result["status"] == "ok"
            assert mcp_result["slides"] == 1
            assert (mcp_output / "deck.pptx").is_file()

            failed = await session.call_tool(
                "gflow_svg_to_pptx", {"svgs": [str(broken)], "out_file": "bad.pptx"}
            )
            error = json.loads(failed.content[0].text)["error"]
            assert error["type"] == "https://gflow-cli.dev/errors/svg-conversion"
            assert error["charged"] == "no"
            assert not (mcp_output / "bad.pptx").exists()
