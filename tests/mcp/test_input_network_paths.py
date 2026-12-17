"""MCP local inputs reject network paths before any filesystem access."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from gflow_cli.mcp import tools
from gflow_cli.mcp import video_captions_tools as captions
from gflow_cli.mcp import video_edit_tools as edit_tools
from gflow_cli.mcp.out_file import is_network_path, network_input_is_refused
from gflow_cli.mcp.video_edit_tools import _confine_numbered_outputs, _preflight_edit_inputs
from gflow_cli.mcp.video_extend_tools import _validate_extend_source
from gflow_cli.paths import numbered_path

_NETWORK = [r"\\host\share\x.png", "//host/share/x.png", r"\??\UNC\host\share\x.png"]


def test_network_input_inside_network_output_dir_is_allowed() -> None:
    assert not network_input_is_refused(r"\\host\share\out\clip.mp4", Path(r"\\host\share\out"))


def test_network_input_outside_network_output_dir_is_refused() -> None:
    assert network_input_is_refused(r"\\host\share\other\clip.mp4", Path(r"\\host\share\out"))


def _map_z_drive(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Z:`` maps to ``\\\\nas\\share``, as Windows resolves a mapped drive (#2150)."""
    real_resolve = Path.resolve

    def _mapped(self: Path, strict: bool = False) -> Path:
        text = str(self)
        if text[:2].casefold() == "z:":
            return Path(r"\\nas\share" + text[2:])
        return real_resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", _mapped)


def test_network_input_inside_resolved_mapped_output_dir_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _map_z_drive(monkeypatch)
    output_dir = Path(r"Z:\gflow")
    assert not network_input_is_refused(r"\\nas\share\gflow\clip.mp4", output_dir)
    assert network_input_is_refused(r"\\nas\share\other\clip.mp4", output_dir)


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


def test_edit_numbered_outputs_are_confined_from_the_callers_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Platform-neutral twin of the mapped-drive test below: never derive from ``resolved``."""
    confined: list[str] = []

    def _record(output: str) -> str:
        confined.append(output)
        return output

    monkeypatch.setattr(edit_tools.common, "_confined_output_file", _record)
    monkeypatch.setattr("gflow_cli.paths.validate_output_target", lambda *a, **k: None)  # pyright: ignore[reportUnknownLambdaType]
    out_file = r"Z:\gflow\e.mp4"
    assert _confine_numbered_outputs(r"\\nas\share\gflow\e.mp4", 2, out_file) is None
    assert confined == [str(numbered_path(Path(out_file), idx)) for idx in (1, 2)]


@pytest.mark.skipif(sys.platform != "win32", reason="drive-letter mapping is Windows-only")
def test_edit_numbered_outputs_on_mapped_drive_are_not_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``Z:`` maps to ``\\\\nas\\share``: resolving must not turn numbered outputs into refusals."""
    real_resolve = Path.resolve

    def _mapped(self: Path, strict: bool = False) -> Path:
        text = str(self)
        if text[:2].casefold() == "z:":
            return Path(r"\\nas\share" + text[2:])
        return real_resolve(self, strict)

    monkeypatch.setattr(Path, "resolve", _mapped)
    monkeypatch.setattr(Path, "is_dir", lambda self: False)  # pyright: ignore[reportUnknownLambdaType]
    monkeypatch.setattr("gflow_cli.paths.validate_output_target", lambda *a, **k: None)  # pyright: ignore[reportUnknownLambdaType]
    with patch.object(tools, "get_settings") as settings:
        settings.return_value.output_dir = Path(r"Z:\gflow")
        resolved = tools._resolve_out_file(r"Z:\gflow\e.mp4")
        assert resolved == r"\\nas\share\gflow\e.mp4"
        assert _confine_numbered_outputs(resolved, 2, r"Z:\gflow\e.mp4") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("value", _NETWORK)
async def test_instruction_refs_rejected_before_resolve(value: str) -> None:
    real_resolve = Path.resolve

    def _only_local(self: Path, strict: bool = False) -> Path:
        # The configured output dir may be resolved (a mapped drive, #2150); the ref never.
        if is_network_path(str(self)):
            raise AssertionError("network ref resolved")
        return real_resolve(self, strict)

    with (
        patch.object(Path, "resolve", _only_local),
        patch.object(tools, "_run_instructions_op", side_effect=AssertionError("client used")),
    ):
        added = await tools.gflow_instructions_add(project="p", title="t", text="x", refs=[value])
        applied = await tools.gflow_instructions_apply(
            project="p", cards=[{"title": "t", "text": "x", "ref": [value]}]
        )
    for result in (added, applied):
        assert result["status"] == "error"
        assert result["error"]["title"] == "Invalid Input"


def test_network_input_inside_resolved_network_output_dir_with_dotdot_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configured ``\\\\nas\\share\\cache\\..\\gflow`` still accepts its resolved outputs."""
    configured = r"\\nas\share\cache\..\gflow"

    def _resolve(self: Path, strict: bool = False) -> Path:
        if str(self) != configured:
            raise AssertionError(f"candidate resolved: {self}")
        return Path(r"\\nas\share\gflow")

    monkeypatch.setattr(Path, "resolve", _resolve)
    output_dir = Path(configured)
    assert not network_input_is_refused(r"\\nas\share\gflow\clip.mp4", output_dir)
    assert network_input_is_refused(r"\\nas\share\cache\..\gflow\clip.mp4", output_dir)
    assert network_input_is_refused(r"\\nas\share\other\clip.mp4", output_dir)
