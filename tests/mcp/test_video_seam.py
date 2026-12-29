"""MCP tests for `gflow_video_seam` (#2171)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from gflow_cli.config import reset_settings
from gflow_cli.mcp.server import build_app
from gflow_cli.mcp.video_seam_tools import gflow_video_seam
from tests.services.test_video_seam import _write_clip


@pytest.mark.asyncio
async def test_mcp_video_seam_succeeds_inside_output_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    clip_a = _write_clip(tmp_path / "a.mp4", start_t=0.0, duration_s=2.5, fps=12)
    clip_b = _write_clip(tmp_path / "b.mp4", start_t=1.2, duration_s=2.5, fps=12)

    out = await gflow_video_seam(str(clip_a), str(clip_b), overlap=1.0, sample_fps=12.0)
    assert out["status"] == "succeeded"
    assert abs(out["drift"] - 0.3) <= (1.0 / 12.0) + 1e-3
    reset_settings()


@pytest.mark.asyncio
async def test_mcp_video_seam_refuses_outside_input_and_bad_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    outside = tmp_path / "outside.mp4"
    _write_clip(outside, start_t=0.0, duration_s=1.5, fps=12)
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    reset_settings()
    build_app(transport="http")

    refused = await gflow_video_seam(str(outside), str(outside), overlap=1.0)
    assert refused["status"] == "error"
    assert refused["error"]["charged"] == "no"

    bad = await gflow_video_seam(
        str(out_dir / "a.mp4"),
        str(out_dir / "b.mp4"),
        overlap=True,  # type: ignore[arg-type]
    )
    assert bad["status"] == "error"
    assert bad["error"]["charged"] == "no"
    assert "overlap" in bad["error"]["detail"]
    reset_settings()


@pytest.mark.asyncio
async def test_mcp_video_seam_registered_under_no_spend(mcp_server: Any) -> None:
    tools = mcp_server._tool_manager._tools  # pyright: ignore[reportPrivateUsage]
    assert "gflow_video_seam" in tools
    from gflow_cli.mcp.server import _SPEND_TOOLS  # pyright: ignore[reportPrivateUsage]

    assert "gflow_video_seam" not in _SPEND_TOOLS
