"""Unit tests for the local video seam finder (#2171)."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import av
import numpy as np
import pytest

from gflow_cli.errors import VideoAssemblyError
from gflow_cli.services import video_seam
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


def test_unknown_duration_retains_only_the_rolling_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = _write_clip(tmp_path / "a.mp4", start_t=0, duration_s=5, fps=12)
    monkeypatch.setattr(video_seam, "_container_duration", lambda stream: None)
    _, _, frames = video_seam._decode_window(clip, tail=True, overlap=0.25, sample_fps=12)
    assert 3 <= len(frames) <= 4
    assert frames[-1][0] == pytest.approx(5 - 1 / 12)


@pytest.mark.parametrize("tail", [True, False])
def test_high_fps_decode_retains_only_sampling_candidates(tmp_path: Path, tail: bool) -> None:
    clip = _write_clip(tmp_path / "fast.mp4", start_t=0, duration_s=2, fps=60)
    _, _, frames = video_seam._decode_window(clip, tail=tail, overlap=1.0, sample_fps=4)
    assert len(frames) <= 12
    assert all(isinstance(pixels, bytes) and len(pixels) == 96 * 54 for _, pixels in frames)
    _, start, times, _ = _sample_window_frames(clip, tail=tail, overlap=1.0, sample_fps=4)
    assert times == pytest.approx([start + k / 4 for k in range(4 if tail else 5)])


def test_unknown_tail_refuses_overflow_without_discarding_frames(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = _write_clip(tmp_path / "a.mp4", start_t=0, duration_s=2, fps=12)
    monkeypatch.setattr(video_seam, "_container_duration", lambda _: None)
    monkeypatch.setattr(video_seam, "_MAX_WINDOW_FRAMES", 8)
    with pytest.raises(VideoAssemblyError, match="frame limit"):
        _sample_window_frames(clip, tail=True, overlap=1.0, sample_fps=4)


@pytest.mark.parametrize("tail", [True, False])
def test_nearest_frames_stay_inside_the_window(tmp_path: Path, tail: bool) -> None:
    clip = _write_clip(tmp_path / "a.mp4", start_t=0, duration_s=2, fps=8)
    _, start, times, _ = _sample_window_frames(clip, tail=tail, overlap=0.225, sample_fps=24)
    assert times and all(start <= t <= start + 0.225 for t in times)


def test_no_frame_inside_tail_refuses_instead_of_cutting_early(tmp_path: Path) -> None:
    a = _write_clip(tmp_path / "a.mp4", start_t=0, duration_s=2, fps=8)
    b = _write_clip(tmp_path / "b.mp4", start_t=1.75, duration_s=2, fps=8)
    with pytest.raises(VideoAssemblyError, match="overlap") as caught:
        find_video_seam(a, b, overlap=0.1)
    assert caught.value.charged == "no"


def test_unknown_duration_uses_the_final_frames_duration(tmp_path: Path) -> None:
    clip = tmp_path / "variable.mkv"
    with av.open(str(clip), "w") as container:
        stream: Any = container.add_stream("ffv1", rate=24)
        stream.width = stream.height = 32
        stream.pix_fmt = "yuv420p"
        for i in range(25):
            frame = av.VideoFrame.from_ndarray(np.full((32, 32, 3), i, np.uint8), format="rgb24")
            frame.pts = i
            for packet in stream.encode(frame):
                packet.duration = 24 if packet.pts == 24 else 1
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)

    # The last frame starts at 1 s and lasts 1 s. No frame starts in the last half second.
    with pytest.raises(VideoAssemblyError, match="No video frame starts"):
        _sample_window_frames(clip, tail=True, overlap=0.5, sample_fps=24)
    duration, start, times, _ = _sample_window_frames(clip, tail=True, overlap=1.5, sample_fps=24)
    assert (duration, start, times[-1]) == pytest.approx((2.0, 0.5, 1.0))


def test_sample_budget_applies_before_decode(tmp_path: Path) -> None:
    path = tmp_path / "missing.mp4"
    with pytest.raises(VideoAssemblyError, match="does not exist"):
        find_video_seam(path, path, overlap=10, sample_fps=24)
    with pytest.raises(VideoAssemblyError, match="240"):
        find_video_seam(path, path, overlap=10.01, sample_fps=24)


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


def _write_clip_with_pts_offset(
    path: Path, *, start_t: float, duration_s: float, pts_offset_s: float, fps: int = 12
) -> Path:
    total = int(round(duration_s * fps))
    offset_pts = int(round(pts_offset_s * fps))
    with av.open(str(path), mode="w") as container:
        stream: Any = container.add_stream("mpeg4", rate=fps)
        stream.width = 128
        stream.height = 72
        stream.pix_fmt = "yuv420p"
        for i in range(total):
            t = start_t + i / fps
            luma = _moving_bar_frame(t, width=128, height=72)
            rgb = np.repeat(luma[:, :, None], 3, axis=2)
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = offset_pts + i
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def test_find_video_seam_normalizes_nonzero_pts_origin(tmp_path: Path) -> None:
    clip_a = _write_clip_with_pts_offset(
        tmp_path / "a_off.mkv", start_t=0.0, duration_s=2.5, pts_offset_s=5.0, fps=12
    )
    clip_b = _write_clip_with_pts_offset(
        tmp_path / "b_off.mkv", start_t=1.25, duration_s=2.5, pts_offset_s=8.0, fps=12
    )
    with av.open(str(clip_a)) as ca, av.open(str(clip_b)) as cb:
        assert (next(ca.decode(video=0)).time or 0.0) >= 4.9
        assert (next(cb.decode(video=0)).time or 0.0) >= 7.9

    result = find_video_seam(clip_a, clip_b, overlap=1.0, sample_fps=12.0)
    assert result.score < 0.08
    assert result.score < result.nominal_score
    assert 1.5 - 1e-3 <= result.cut_a <= 2.5 + 1e-3
    assert 0.0 - 1e-3 <= result.cut_b <= 1.0 + 1e-3
    assert abs(result.drift - 0.25) <= (1.0 / 12.0) + 1e-3


def test_find_video_seam_ignores_longer_audio_container_duration(tmp_path: Path) -> None:
    clip_a = tmp_path / "a_long_audio.mkv"
    clip_b = _write_clip(tmp_path / "b_plain.mp4", start_t=1.5, duration_s=2.0, fps=12)
    with av.open(str(clip_a), mode="w") as container:
        vstream: Any = container.add_stream("mpeg4", rate=12)
        vstream.width = 128
        vstream.height = 72
        vstream.pix_fmt = "yuv420p"
        astream: Any = container.add_stream("aac", rate=16000)
        for i in range(30):  # 2.5s video
            luma = _moving_bar_frame(i / 12.0, width=128, height=72)
            rgb = np.repeat(luma[:, :, None], 3, axis=2)
            vframe = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            for packet in vstream.encode(vframe):
                container.mux(packet)
        for packet in vstream.encode():
            container.mux(packet)
        for i in range(80):  # ~5.1s audio (longer than video)
            aframe = av.AudioFrame.from_ndarray(
                np.zeros((1, 1024), dtype=np.float32), format="fltp", layout="mono"
            )
            aframe.sample_rate = 16000
            aframe.pts = i * 1024
            for packet in astream.encode(aframe):
                container.mux(packet)
        for packet in astream.encode():
            container.mux(packet)

    result = find_video_seam(clip_a, clip_b, overlap=1.0, sample_fps=12.0)
    assert result.score < 0.08
    assert abs(result.drift - 0.0) <= (1.0 / 12.0) + 1e-3


def test_numpy_blocked_score_matrix_matches_pure_python_across_blocks() -> None:
    frames_a = [
        _moving_bar_frame(i * 0.05, width=96, height=54).astype(np.float64).ravel().tolist()
        for i in range(20)
    ]
    frames_b = [
        _moving_bar_frame(0.1 + i * 0.05, width=96, height=54).astype(np.float64).ravel().tolist()
        for i in range(20)
    ]
    mat_np = compute_score_matrix(frames_a, frames_b, use_numpy=True)
    mat_py = compute_score_matrix(frames_a, frames_b, use_numpy=False)
    for row_np, row_py in zip(mat_np, mat_py, strict=True):
        for v_np, v_py in zip(row_np, row_py, strict=True):
            assert abs(v_np - v_py) < 1e-6
