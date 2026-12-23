"""Direct MCP behavior for local SVG to PowerPoint conversion."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("pptx")

from gflow_cli.mcp import svg_pptx_tool, tools  # noqa: E402

_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 90">'
    '<text x="8" y="20" font-size="12">Hello</text></svg>'
)


@pytest.mark.asyncio
async def test_tool_writes_confined_deck(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "in.svg"
    src.write_text(_SVG, encoding="utf-8")
    out_dir = tmp_path / "out"
    monkeypatch.setattr(
        tools, "get_settings", lambda: SimpleNamespace(output_dir=out_dir, storage_uri=None)
    )

    result = await svg_pptx_tool.gflow_svg_to_pptx(svgs=[str(src)], out_file="decks/a.pptx")

    assert result["status"] == "ok"
    assert result["text_boxes"] == 1
    assert Path(result["output_file"]).is_file()
    assert Path(result["output_file"]).parent == (out_dir / "decks").resolve()


@pytest.mark.asyncio
async def test_tool_rejects_escape_missing_input_and_existing_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "in.svg"
    src.write_text(_SVG, encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "taken.pptx").write_bytes(b"x")
    monkeypatch.setattr(
        tools, "get_settings", lambda: SimpleNamespace(output_dir=out_dir, storage_uri=None)
    )

    escape = await svg_pptx_tool.gflow_svg_to_pptx(svgs=[str(src)], out_file="../escape.pptx")
    missing = await svg_pptx_tool.gflow_svg_to_pptx(
        svgs=[str(tmp_path / "no.svg")], out_file="b.pptx"
    )
    empty = await svg_pptx_tool.gflow_svg_to_pptx(svgs=[], out_file="c.pptx")
    taken = await svg_pptx_tool.gflow_svg_to_pptx(svgs=[str(src)], out_file="taken.pptx")

    assert escape["status"] == "error"
    assert missing["status"] == "error"
    assert empty["status"] == "error"
    assert taken["error"]["type"] == "https://gflow-cli.dev/errors/svg-conversion"
    assert taken["error"]["charged"] == "no"
    assert not (tmp_path / "escape.pptx").exists()


@pytest.mark.asyncio
async def test_tool_reports_a_parent_that_is_a_file_as_a_conversion_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "in.svg"
    src.write_text(_SVG, encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "blocked").write_bytes(b"x")
    monkeypatch.setattr(
        tools, "get_settings", lambda: SimpleNamespace(output_dir=out_dir, storage_uri=None)
    )

    result = await svg_pptx_tool.gflow_svg_to_pptx(svgs=[str(src)], out_file="blocked/deck.pptx")

    assert result["error"]["type"] == "https://gflow-cli.dev/errors/svg-conversion"
    assert result["error"]["charged"] == "no"


@pytest.mark.asyncio
async def test_tool_refuses_more_svgs_than_the_cap_before_touching_the_filesystem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.svg_pptx import limits

    monkeypatch.setattr(limits, "MAX_SVGS", 2, raising=False)
    monkeypatch.setattr(
        tools, "get_settings", lambda: SimpleNamespace(output_dir=tmp_path, storage_uri=None)
    )

    result = await svg_pptx_tool.gflow_svg_to_pptx(
        svgs=[str(tmp_path / f"{i}.svg") for i in range(3)], out_file="d.pptx"
    )

    assert result["status"] == "error"
    assert "more than 2 SVG" in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "\\\\fileserver\\share\\a.svg",
        "//fileserver/share/a.svg",
        "\\\\?\\UNC\\fileserver\\share\\a.svg",
        "/\\fileserver/share/a.svg",
        "\\??\\UNC\\fileserver\\share\\a.svg",
        "/??/UNC/fileserver/share/a.svg",
        "\\\\.\\C:\\x.svg",
        "//?/UNC/fileserver/share/a.svg",
        "//./C:/x.svg",
    ],
)
async def test_tool_refuses_network_paths_before_any_filesystem_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    touched: list[str] = []
    real_is_file = Path.is_file

    def spy(self: Path) -> bool:
        touched.append(str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", spy)
    monkeypatch.setattr(
        tools, "get_settings", lambda: SimpleNamespace(output_dir=tmp_path, storage_uri=None)
    )

    result = await svg_pptx_tool.gflow_svg_to_pptx(svgs=[path], out_file="d.pptx")

    assert result["status"] == "error"
    assert "network" in str(result).lower()
    assert str(Path(path)) not in touched  # the settings may look for their own .env files


@pytest.mark.asyncio
async def test_tool_accepts_a_deck_at_the_slide_cap_and_a_one_character_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.svg_pptx import limits

    first, second = tmp_path / "a.svg", tmp_path / "b.svg"
    first.write_text(_SVG, encoding="utf-8")
    second.write_text(_SVG, encoding="utf-8")
    monkeypatch.setattr(limits, "MAX_SVGS", 2, raising=False)
    monkeypatch.setattr(
        tools, "get_settings", lambda: SimpleNamespace(output_dir=tmp_path, storage_uri=None)
    )

    deck = await svg_pptx_tool.gflow_svg_to_pptx(svgs=[str(first), str(second)], out_file="d.pptx")
    short = await svg_pptx_tool.gflow_svg_to_pptx(svgs=["/"], out_file="e.pptx")

    assert deck["slides"] == 2
    assert short["status"] == "error"
    assert "not found" in str(short)


def test_agents_are_told_the_tool_needs_the_pptx_extra() -> None:
    from gflow_cli.mcp.instructions import build_mcp_instructions
    from gflow_cli.mcp.server import server

    description = server._tool_manager._tools["gflow_svg_to_pptx"].description or ""  # noqa: SLF001

    assert "gflow-cli[pptx]" in description
    assert "gflow-cli[pptx]" in build_mcp_instructions(no_spend=True)
    assert "[pptx]" in build_mcp_instructions()


def test_svg_pptx_adapter_imports_first_in_fresh_interpreter() -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import gflow_cli.mcp.svg_pptx_tool"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
