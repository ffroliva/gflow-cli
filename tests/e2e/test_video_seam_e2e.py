"""Hermetic end-to-end tests for `gflow video seam` and `gflow_video_seam` (#2171).

Cost: zero. Generates tiny local synthetic MP4 clips with PyAV; no Flow calls or credits.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main
from gflow_cli.config import reset_settings
from gflow_cli.mcp.video_seam_tools import gflow_video_seam
from tests.services.test_video_seam import _write_clip

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_media]


def test_video_seam_cli_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    clip_a = _write_clip(tmp_path / "a.mp4", start_t=0.0, duration_s=2.5, fps=12)
    clip_b = _write_clip(tmp_path / "b.mp4", start_t=1.9, duration_s=2.5, fps=12)
    unrelated = _write_clip(tmp_path / "u.mp4", start_t=0.0, duration_s=2.5, fps=12, unrelated=True)

    # Matching shifted pair: nominal start in source = 1.5, actual = 1.9 -> drift = -0.4s.
    res = CliRunner().invoke(
        main,
        [
            "video",
            "seam",
            str(clip_a),
            str(clip_b),
            "--overlap",
            "1.0",
            "--sample-fps",
            "12",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    cli_payload = json.loads(res.stdout)
    assert cli_payload["status"] == "succeeded"
    assert abs(cli_payload["drift"] - (-0.4)) <= (1.0 / 12.0) + 1e-3

    # Unrelated pair fails cleanly with charged="no".
    bad = CliRunner().invoke(
        main,
        [
            "video",
            "seam",
            str(clip_a),
            str(unrelated),
            "--overlap",
            "1.0",
            "--sample-fps",
            "12",
            "--json",
        ],
    )
    assert bad.exit_code != 0
    bad_payload = json.loads(bad.stdout)
    assert bad_payload["status"] == "fail"
    assert bad_payload["error"]["charged"] == "no"
    reset_settings()


@pytest.mark.asyncio
async def test_video_seam_mcp_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    clip_a = _write_clip(tmp_path / "a.mp4", start_t=0.0, duration_s=2.5, fps=12)
    clip_b = _write_clip(tmp_path / "b.mp4", start_t=1.9, duration_s=2.5, fps=12)

    mcp_payload = await gflow_video_seam(str(clip_a), str(clip_b), overlap=1.0, sample_fps=12.0)
    assert mcp_payload["status"] == "succeeded"
    assert abs(mcp_payload["drift"] - (-0.4)) <= (1.0 / 12.0) + 1e-3
    reset_settings()
