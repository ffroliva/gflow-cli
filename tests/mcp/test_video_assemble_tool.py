"""Direct MCP behavior for local video assembly."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import av
import numpy as np
import pytest

from gflow_cli.mcp import tools
from gflow_cli.mcp import video_assembly as assembly_tool


@pytest.mark.asyncio
@pytest.mark.parametrize("parameter", ["clips", "music", "voiceover"])
@pytest.mark.parametrize(
    "value", [r"\\host\share\x.mp4", "//host/share/x.mp4", r"\??\UNC\host\share\x.mp4"]
)
async def test_assembly_rejects_network_input_before_path(parameter: str, value: str) -> None:
    with (
        patch("gflow_cli.mcp.video_assembly.Path", side_effect=AssertionError("Path called")),
        patch("gflow_cli.mcp.tools.Path", side_effect=AssertionError("Path called")),
    ):
        kwargs: dict[str, Any] = {parameter: [value] if parameter == "clips" else value}
        kwargs.setdefault("clips", [])
        result = await assembly_tool.gflow_video_assemble(out_file="x.mp4", **kwargs)
    assert result["status"] == "error"
    assert result["error"]["title"] == "Invalid Input"


def _clip(path: Path) -> None:
    with av.open(str(path), "w", format="mp4") as output:
        stream = output.add_stream("mpeg4", rate=10)
        stream.width, stream.height = 64, 48
        stream.pix_fmt = "yuv420p"
        for index in range(5):
            frame = av.VideoFrame.from_ndarray(
                np.zeros((48, 64, 3), dtype=np.uint8), format="rgb24"
            )
            frame.pts = index
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)


@pytest.mark.asyncio
async def test_direct_tool_returns_assembly_result_and_keeps_no_spend_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "clip.mp4"
    _clip(source)
    monkeypatch.setattr(
        tools,
        "get_settings",
        lambda: SimpleNamespace(output_dir=tmp_path, storage_uri="gs://bucket/path"),
    )
    monkeypatch.setattr(assembly_tool, "resolve_assembly_input", lambda value, **_: source)

    result = await tools.gflow_video_assemble(clips=[str(source)], out_file="nested/joined")

    assert result["status"] == "succeeded"
    assert result["clips_count"] == 1
    assert Path(result["output_file"]).is_file()
    assert (tmp_path / "nested").is_dir()
    assert result["video_stream"]["width"] == 64


@pytest.mark.asyncio
async def test_direct_tool_maps_local_failure_to_problem_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "clip.mp4"
    _clip(source)
    monkeypatch.setattr(
        tools,
        "get_settings",
        lambda: SimpleNamespace(output_dir=tmp_path, storage_uri="gs://bucket/path"),
    )
    monkeypatch.setattr(assembly_tool, "resolve_assembly_input", lambda value, **_: source)

    result = await tools.gflow_video_assemble(clips=[str(source)], out_file="clip.mp4")

    assert result["status"] == "error"
    assert result["error"]["type"] == "https://gflow-cli.dev/errors/video-assembly"
    assert result["error"]["charged"] == "no"


def test_video_assembly_adapter_imports_first_in_fresh_interpreter() -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import gflow_cli.mcp.video_assembly"],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
