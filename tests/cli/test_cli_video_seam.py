"""CLI tests for `gflow video seam` (#2171)."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from gflow_cli.cli import main
from tests.services.test_video_seam import _write_clip


def test_cli_video_seam_json_and_table(tmp_path: Path) -> None:
    clip_a = _write_clip(tmp_path / "a.mp4", start_t=0.0, duration_s=2.5, fps=12)
    clip_b = _write_clip(tmp_path / "b.mp4", start_t=1.2, duration_s=2.5, fps=12)

    runner = CliRunner()
    res_json = runner.invoke(
        main, ["video", "seam", str(clip_a), str(clip_b), "--overlap", "1.0", "--json"]
    )
    assert res_json.exit_code == 0, res_json.output
    data = json.loads(res_json.output)
    assert data["status"] == "succeeded"
    assert abs(data["drift"] - 0.3) <= (1.0 / 12.0) + 1e-3

    res_table = runner.invoke(
        main,
        ["video", "seam", str(clip_a), str(clip_b), "--overlap", "1.0", "--sample-fps", "12"],
    )
    assert res_table.exit_code == 0, res_table.output
    assert "Video seam" in res_table.output


def test_cli_video_seam_rejects_invalid_ranges_with_exit_2(tmp_path: Path) -> None:
    clip = _write_clip(tmp_path / "a.mp4", start_t=0.0, duration_s=1.0, fps=12)
    runner = CliRunner()
    for flags in (
        ["--overlap", "0"],
        ["--overlap", "61"],
        ["--overlap", "1.0", "--max-score", "0"],
        ["--overlap", "1.0", "--max-score", "1.5"],
        ["--overlap", "1.0", "--sample-fps", "0.5"],
        ["--overlap", "1.0", "-o", "id"],
    ):
        res = runner.invoke(main, ["video", "seam", str(clip), str(clip), *flags])
        assert res.exit_code == 2, (flags, res.output)


def test_cli_video_seam_reports_rejected_seam(tmp_path: Path) -> None:
    clip_a = _write_clip(tmp_path / "a.mp4", start_t=0.0, duration_s=2.0, fps=12)
    clip_b = _write_clip(tmp_path / "b.mp4", start_t=0.0, duration_s=2.0, fps=12, unrelated=True)

    res = CliRunner().invoke(
        main, ["video", "seam", str(clip_a), str(clip_b), "--overlap", "1.0", "--json"]
    )
    assert res.exit_code != 0
    payload = json.loads(res.stdout)
    assert payload["status"] == "fail"
    assert payload["error"]["charged"] == "no"


def test_cli_video_seam_reports_excessive_sample_count() -> None:
    res = CliRunner().invoke(main, ["video", "seam", "a.mp4", "b.mp4", "--overlap", "60", "--json"])
    assert res.exit_code == 1
    assert "240" in json.loads(res.stdout)["error"]["detail"]
