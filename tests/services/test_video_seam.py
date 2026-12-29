"""Unit tests for the local video seam finder (#2171)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import av
import numpy as np
import pytest

from gflow_cli.errors import VideoAssemblyError
from gflow_cli.services.video_seam import (
    _sample_window_frames,
    compute_score_matrix,
    find_video_seam,
    seam_result_payload,
)


def _moving_bar_frame(
    t: float, *, width: int = 128, height: int = 72, brightness: int = 0
) -> np.ndarray:
    """Deterministic grayscale moving pattern with crisp edges and non-zero contrast."""
    y_grid, x_grid = np.mgrid[0:height, 0:width].astype(np.float64)
    center_x = 18.0 + 42.0 * t
    center_y = 14.0 + 18.0 * math.sin(t * 2.2)
    bar = np.exp(-((x_grid - center_x) ** 2) / 55.0) * 180.0
    box = ((np.abs(x_grid - center_x * 0.7) < 12) & (np.abs(y_grid - center_y) < 10)).astype(
        np.float64
    ) * 120.0
    bg = 30.0 + (x_grid / width) * 40.0 + (y_grid / height) * 20.0
    return np.clip(bg + bar + box + brightness, 0, 255).astype(np.uint8)


def _unrelated_frame(t: float, *, width: int = 128, height: int = 72) -> np.ndarray:
    """A visually orthogonal moving checkerboard pattern."""
    y_grid, x_grid = np.mgrid[0:height, 0:width].astype(np.float64)
    shift = t * 18.0
    pattern = (((x_grid + shift) // 16 + (y_grid - shift * 0.5) // 16) % 2) * 200.0 + 25.0
    return np.clip(pattern, 0, 255).astype(np.uint8)


def _write_clip(
    path: Path,
    *,
    start_t: float,
    duration_s: float,
    fps: int = 24,
    width: int = 128,
    height: int = 72,
    brightness: int = 0,
    unrelated: bool = False,
) -> Path:
    total = int(round(duration_s * fps))
    with av.open(str(path), mode="w") as container:
        stream: Any = container.add_stream("libx264", rate=fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        for i in range(total):
            t = start_t + i / fps
            luma = (
                _unrelated_frame(t, width=width, height=height)
                if unrelated
                else _moving_bar_frame(t, width=width, height=height, brightness=brightness)
            )
            rgb = np.repeat(luma[:, :, None], 3, axis=2)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


@pytest.mark.parametrize("expected_drift", [0.0, 0.4, -0.4])
def test_find_video_seam_recovers_signed_drift(tmp_path: Path, expected_drift: float) -> None:
    # A covers [0, 3.0], overlap = 1.0 -> a_from = 2.0.
    # If B starts at source time (2.0 - expected_drift), then the same picture appears
    # `expected_drift` seconds later in B than its nominal position (cut_a - a_from).
    clip_a = _write_clip(tmp_path / "a.mp4", start_t=0.0, duration_s=3.0)
    clip_b = _write_clip(tmp_path / "b.mp4", start_t=2.0 - expected_drift, duration_s=3.0)

    result = find_video_seam(clip_a, clip_b, overlap=1.0, sample_fps=24.0)
    assert result.score < 0.05
    assert abs(result.drift - expected_drift) <= (1.0 / 24.0) + 1e-3
    payload = seam_result_payload(result)
    assert payload["status"] == "succeeded"
    assert payload["drift"] == pytest.approx(result.drift, abs=1e-5)


def test_find_video_seam_tolerates_brightness_shift(tmp_path: Path) -> None:
    clip_a = _write_clip(tmp_path / "a.mp4", start_t=0.0, duration_s=3.0, brightness=0)
    clip_b = _write_clip(tmp_path / "b.mp4", start_t=1.7, duration_s=3.0, brightness=35)

    result = find_video_seam(clip_a, clip_b, overlap=1.0, sample_fps=24.0)
    assert result.score < 0.08
    assert abs(result.drift - 0.3) <= (1.0 / 24.0) + 1e-3


def test_find_video_seam_rejects_unrelated_clips(tmp_path: Path) -> None:
    clip_a = _write_clip(tmp_path / "a.mp4", start_t=0.0, duration_s=2.5)
    clip_b = _write_clip(tmp_path / "b.mp4", start_t=0.0, duration_s=2.5, unrelated=True)

    with pytest.raises(VideoAssemblyError, match="No usable seam found") as caught:
        find_video_seam(clip_a, clip_b, overlap=1.0, max_score=0.2)
    assert caught.value.charged == "no"
    assert caught.value.next_action == "none"


def test_numpy_and_pure_python_score_matrices_match(tmp_path: Path) -> None:
    clip_a = _write_clip(tmp_path / "a.mp4", start_t=0.0, duration_s=1.5, fps=12)
    clip_b = _write_clip(tmp_path / "b.mp4", start_t=0.7, duration_s=1.5, fps=12)

    _, _, _, frames_a = _sample_window_frames(clip_a, tail=True, overlap=0.5, sample_fps=6.0)
    _, _, _, frames_b = _sample_window_frames(clip_b, tail=False, overlap=0.5, sample_fps=6.0)

    mat_np = compute_score_matrix(frames_a, frames_b, use_numpy=True)
    mat_py = compute_score_matrix(frames_a, frames_b, use_numpy=False)
    assert len(mat_np) == len(mat_py)
    for row_np, row_py in zip(mat_np, mat_py, strict=True):
        for v_np, v_py in zip(row_np, row_py, strict=True):
            assert abs(v_np - v_py) < 1e-6


@pytest.mark.parametrize(
    ("overlap", "max_score", "sample_fps"),
    [
        (0.0, 0.2, 24.0),
        (-1.0, 0.2, 24.0),
        (61.0, 0.2, 24.0),
        (math.nan, 0.2, 24.0),
        (1.0, 0.0, 24.0),
        (1.0, 1.5, 24.0),
        (1.0, 0.2, 0.5),
        (1.0, 0.2, 61.0),
        (True, 0.2, 24.0),  # type: ignore[arg-type]
    ],
)
def test_find_video_seam_validates_bounds_before_opening_files(
    tmp_path: Path, overlap: float, max_score: float, sample_fps: float
) -> None:
    missing = tmp_path / "missing.mp4"
    with pytest.raises(VideoAssemblyError) as caught:
        find_video_seam(
            missing, missing, overlap=overlap, max_score=max_score, sample_fps=sample_fps
        )
    assert caught.value.charged == "no"
    assert "does not exist" not in str(caught.value)


def test_find_video_seam_rejects_short_missing_and_non_video_files(tmp_path: Path) -> None:
    short = _write_clip(tmp_path / "short.mp4", start_t=0.0, duration_s=0.4, fps=12)
    other = _write_clip(tmp_path / "other.mp4", start_t=0.0, duration_s=1.2, fps=12)
    bad = tmp_path / "not_video.mp4"
    bad.write_bytes(b"not a real mp4")

    with pytest.raises(VideoAssemblyError, match="shorter than overlap"):
        find_video_seam(short, other, overlap=1.0)
    with pytest.raises(VideoAssemblyError, match="does not exist"):
        find_video_seam(tmp_path / "nope.mp4", other, overlap=1.0)
    with pytest.raises(VideoAssemblyError, match="Failed to decode"):
        find_video_seam(bad, other, overlap=0.5)
