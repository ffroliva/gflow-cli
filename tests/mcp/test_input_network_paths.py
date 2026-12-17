"""MCP local inputs reject network paths before any filesystem access."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from gflow_cli.mcp import tools
from gflow_cli.mcp import video_captions_tools as captions
from gflow_cli.mcp.out_file import network_input_is_refused
from gflow_cli.mcp.video_edit_tools import _preflight_edit_inputs
from gflow_cli.mcp.video_extend_tools import _validate_extend_source

_NETWORK = [r"\\host\share\x.png", "//host/share/x.png", r"\??\UNC\host\share\x.png"]


def test_network_input_inside_network_output_dir_is_allowed() -> None:
    assert not network_input_is_refused(r"\\host\share\out\clip.mp4", Path(r"\\host\share\out"))


def test_network_input_outside_network_output_dir_is_refused() -> None:
    assert network_input_is_refused(r"\\host\share\other\clip.mp4", Path(r"\\host\share\out"))


@pytest.mark.parametrize("value", _NETWORK)
def test_image_path_rejected_before_path(value: str) -> None:
    with patch("gflow_cli.mcp.tools.Path", side_effect=AssertionError("Path called")):
        path, error = tools._resolve_image_path(value, title="Invalid", label="Image")
    assert path is None
    assert error is not None
    assert error["status"] == "error"
    assert error["error"]["title"] == "Invalid"


@pytest.mark.parametrize("value", _NETWORK)
def test_extend_source_rejected_before_path(value: str) -> None:
    with patch("gflow_cli.mcp.video_extend_tools.Path", side_effect=AssertionError("Path called")):
        payload, error = _validate_extend_source(value)
    assert payload is None
    assert error is not None
    assert error["status"] == "error"
    assert error["error"]["title"] == "Invalid Video Source"


@pytest.mark.parametrize("value", _NETWORK)
def test_edit_reference_rejected_before_path(value: str) -> None:
    with patch("gflow_cli.mcp.tools.Path", side_effect=AssertionError("Path called")):
        checked, error = _preflight_edit_inputs(
            source="11111111-2222-3333-4444-555555555555",
            prompt="edit",
            model="omni-1.2",
            aspect=None,
            resolution=None,
            count=1,
            reference_images=[value],
            max_credits=None,
            project=None,
            out_file=None,
        )
    assert checked is None
    assert error is not None
    assert error["error"]["title"] == "Invalid Input"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", _NETWORK)
async def test_caption_input_rejected_before_path(value: str) -> None:
    with patch(
        "gflow_cli.mcp.video_captions_tools.Path", side_effect=AssertionError("Path called")
    ):
        result = await captions.gflow_video_transcribe(value)
    assert result["status"] == "error"
    assert result["error"]["title"] == "Invalid Input"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", _NETWORK)
async def test_caption_srt_rejected_before_path(value: str) -> None:
    with patch(
        "gflow_cli.mcp.video_captions_tools.Path", side_effect=AssertionError("Path called")
    ):
        result = await captions.gflow_video_captions("clip.mp4", srt=value)
    assert result["status"] == "error"
    assert result["error"]["title"] == "Invalid Input"
