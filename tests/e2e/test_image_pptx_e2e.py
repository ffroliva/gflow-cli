"""Installed-wheel CLI and MCP coverage for the local SVG to PowerPoint conversion."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from tests.e2e.conftest import InstalledGFlow
from tests.e2e.test_telemetry_local_e2e import clean_home as _clean_home_fixture  # noqa: F401

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_media]

_SLIDE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900">'
    '<g id="background"><rect width="100%" height="100%" fill="navy"/></g>'
    '<g id="title"><text x="800" y="200" text-anchor="middle" font-size="64"'
    ' fill="hsl(0, 0%, 100%)">Quarterly review</text></g>'
    '<image href="logo.png" x="100" y="300" width="200" height="100"/>'
    '<image href="//attacker.invalid/share/logo.png" width="10" height="10"/>'
    "</svg>"
)


def _walk(shapes: Iterable[Any]) -> Iterator[Any]:
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for shape in shapes:
        yield shape
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _walk(shape.shapes)


def _assert_deck_structure(deck: Path) -> None:
    """Open the produced deck and check what a user would see, not only the JSON counts."""
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    prs = Presentation(str(deck))
    assert len(prs.slides) == 1
    shapes = list(_walk(prs.slides[0].shapes))
    assert [s.name for s in prs.slides[0].shapes if s.shape_type == MSO_SHAPE_TYPE.GROUP] == [
        "background",
        "title",
    ]
    background = next(s for s in shapes if s.shape_type == MSO_SHAPE_TYPE.AUTO_SHAPE)
    assert (background.width, background.height) == (prs.slide_width, prs.slide_height)
    assert background.fill.fore_color.rgb == RGBColor(0x00, 0x00, 0x80)  # navy
    texts = [s.text_frame.text for s in shapes if s.has_text_frame and s.text_frame.text]
    assert texts == ["Quarterly review"]
    pictures = [s for s in shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
    assert [(p.image.content_type, p.image.size) for p in pictures] == [("image/png", (4, 2))]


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
    Image.new("RGB", (4, 2), "orange").save(tmp_path / "logo.png")  # a sibling layer image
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
    assert cli_result["pictures"] == 1
    assert cli_result["groups"] == 2
    assert cli_result["skipped_images"] == ["//attacker.invalid/share/logo.png"]
    assert cli_result["degraded"] == {}
    _assert_deck_structure(cli_output)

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
            assert mcp_result["degraded"] == {}
            _assert_deck_structure(mcp_output / "deck.pptx")

            failed = await session.call_tool(
                "gflow_svg_to_pptx", {"svgs": [str(broken)], "out_file": "bad.pptx"}
            )
            error = json.loads(failed.content[0].text)["error"]
            assert error["type"] == "https://gflow-cli.dev/errors/svg-conversion"
            assert error["charged"] == "no"
            assert not (mcp_output / "bad.pptx").exists()
