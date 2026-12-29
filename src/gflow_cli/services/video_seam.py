"""Read-only local seam finder for overlapping video clips (#2171)."""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gflow_cli.errors import VideoAssemblyError

_SAMPLE_W = 96
_SAMPLE_H = 54
_PIXELS = _SAMPLE_W * _SAMPLE_H
_MAX_WINDOW_FRAMES = 16_384  # 81 MiB of luma, enough for a 60 s tail at 240 fps.
_EPS = 1e-6
_NORM_WEIGHT = 0.6
_GRAD_WEIGHT = 0.4

MAX_OVERLAP_S = 60.0
DEFAULT_MAX_SCORE = 0.2
DEFAULT_SAMPLE_FPS = 24.0
MIN_SAMPLE_FPS = 1.0
MAX_SAMPLE_FPS = 60.0
MAX_SAMPLE_INTERVALS = 240

_BLOCK = 16
_INSTALL_HINT = "Install the video-chain extra with `pip install 'gflow-cli[chain]'` and try again."


@dataclass(frozen=True)
class SeamResult:
    """Best cut point inside the overlap window of two sequential clips."""

    clip_a: Path
    clip_b: Path
    overlap: float
    a_from: float
    cut_a: float
    cut_b: float
    drift: float
    score: float
    nominal_score: float
    max_score: float
    sample_fps: float
    frames_a: int
    frames_b: int


def seam_result_payload(result: SeamResult) -> dict[str, Any]:
    """Stable JSON payload shared by the CLI and MCP adapters."""
    return {
        "status": "succeeded",
        "clip_a": str(result.clip_a),
        "clip_b": str(result.clip_b),
        "overlap": round(result.overlap, 6),
        "a_from": round(result.a_from, 6),
        "cut_a": round(result.cut_a, 6),
        "cut_b": round(result.cut_b, 6),
        "drift": round(result.drift, 6),
        "score": round(result.score, 6),
        "nominal_score": round(result.nominal_score, 6),
        "max_score": round(result.max_score, 6),
        "sample_fps": round(result.sample_fps, 6),
        "frames_a": result.frames_a,
        "frames_b": result.frames_b,
    }


def _fail(detail: str, *, hint: str | None = None) -> VideoAssemblyError:
    return VideoAssemblyError(
        detail,
        charged="no",
        next_action="none",
        remediation_hint=hint,
    )


def _require_finite_float(
    name: str, value: object, *, low: float, high: float, open_low: bool
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _fail(f"{name} must be a number, got {value!r}.")
    number = float(value)
    if not math.isfinite(number):
        raise _fail(f"{name} must be finite, got {value!r}.")
    too_low = number <= low if open_low else number < low
    if too_low or number > high:
        bound = f"({low}, {high}]" if open_low else f"[{low}, {high}]"
        raise _fail(f"{name} must be in {bound}, got {number}.")
    return number


def _require_file(name: str, path: Path) -> Path:
    try:
        exists = path.is_file()
    except OSError as exc:
        raise _fail(f"Cannot read {name}: {path} ({exc}).") from exc
    if not exists:
        raise _fail(f"{name} does not exist or is not a file: {path}.")
    return path


def _import_av() -> Any:
    try:
        import av  # pyright: ignore[reportMissingImports]
    except ImportError as exc:
        raise _fail(
            "PyAV is required for `gflow video seam`.",
            hint=_INSTALL_HINT,
        ) from exc
    return av


def _import_numpy() -> Any | None:
    try:
        import numpy  # pyright: ignore[reportMissingImports]
    except ImportError:
        return None
    return numpy


def _frame_to_luma(frame: Any) -> bytes:
    """Pack one grayscale frame without row padding."""
    gray = frame.reformat(width=_SAMPLE_W, height=_SAMPLE_H, format="gray")
    plane = gray.planes[0]
    raw = bytes(plane)
    stride = int(plane.line_size)
    if stride == _SAMPLE_W:
        return raw[:_PIXELS]
    return b"".join(raw[y * stride : y * stride + _SAMPLE_W] for y in range(_SAMPLE_H))


def _relative_frames(container: Any, stream: Any, est_step: float) -> Iterator[tuple[float, Any]]:
    origin_s: float | None = None
    for idx, frame in enumerate(container.decode(video=0)):
        if frame.time is not None:
            pts = float(frame.time)
        elif frame.pts is not None and stream.time_base is not None:
            pts = float(frame.pts * stream.time_base)
        else:
            pts = idx * est_step
        if origin_s is None:
            origin_s = pts
        yield pts - origin_s, frame


def _stream_fps(stream: Any) -> float:
    for candidate in (stream.average_rate, stream.guessed_rate, stream.base_rate):
        if candidate:
            fps = float(candidate)
            if fps > 0 and math.isfinite(fps):
                return fps
    return DEFAULT_SAMPLE_FPS


def _check_duration(
    duration_s: float, *, overlap: float, sample_fps: float, clip_path: Path
) -> None:
    if duration_s + _EPS < overlap:
        raise _fail(
            f"Clip duration ({duration_s:.3f}s) is shorter than overlap "
            f"({overlap:.3f}s): {clip_path}."
        )
    if duration_s + _EPS < 1.0 / sample_fps:
        raise _fail(
            f"Clip duration ({duration_s:.3f}s) is shorter than one sample frame "
            f"at {sample_fps:.2f} fps: {clip_path}."
        )


def _container_duration(stream: Any) -> float | None:
    """Return metadata duration from the video stream only (never all-track container)."""
    if stream.duration is not None and stream.time_base is not None:
        return float(stream.duration * stream.time_base)
    return None


def _frame_duration(frame: Any, fallback: float) -> float:
    duration = getattr(frame, "duration", None)
    if duration and duration > 0 and frame.time_base is not None:
        return float(duration * frame.time_base)
    return fallback


def _retain_candidate(
    frames: deque[tuple[float, bytes]],
    pts: float,
    frame: Any,
    *,
    start: float | None,
    step: float,
    overlap: float,
) -> None:
    if frames and frames[-1][0] == pts:
        frames.pop()  # Equal distances prefer the later frame.
    if start is None:
        # The tail's sampling times are unknown until the final frame arrives.
        while frames and frames[0][0] < pts - overlap - _EPS:
            frames.popleft()
    elif len(frames) >= 2:
        # Only the first and last frames between adjacent targets can be nearest.
        if math.floor((frames[-2][0] - start) / step) == math.floor((pts - start) / step):
            frames.pop()
    if len(frames) >= _MAX_WINDOW_FRAMES:
        raise _fail("Video overlap exceeds the frame limit.", hint="Use a shorter overlap.")
    frames.append((pts, _frame_to_luma(frame)))


def _decode_window(
    clip_path: Path, *, tail: bool, overlap: float, sample_fps: float
) -> tuple[float | None, float, list[tuple[float, bytes]]]:
    av = _import_av()
    step = 1.0 / sample_fps
    collected: deque[tuple[float, bytes]] = deque()
    last_frame = None
    # Only the caller's open file may supply bytes. Playlists can reference other paths.
    options = {
        "format_whitelist": "mov,matroska,avi,mpegts,mpeg,asf,flv,ogg",
        "protocol_whitelist": "none",
    }
    try:
        with (
            clip_path.open("rb") as source,
            av.open(source, container_options=options) as container,
        ):
            if not container.streams.video:
                raise _fail(f"No video stream found in {clip_path}.")
            stream = container.streams.video[0]
            est_step = 1.0 / _stream_fps(stream)
            duration_s = _container_duration(stream)
            start = None if tail else 0.0
            floor = -math.inf if tail else -_EPS
            if duration_s is not None:
                _check_duration(
                    duration_s, overlap=overlap, sample_fps=sample_fps, clip_path=clip_path
                )
                if tail:
                    start = max(0.0, duration_s - overlap)
                    floor = duration_s - overlap - step
            for rel_pts, frame in _relative_frames(container, stream, est_step):
                if not tail and rel_pts > overlap + step:
                    break
                if rel_pts >= floor:
                    _retain_candidate(
                        collected, rel_pts, frame, start=start, step=step, overlap=overlap
                    )
                    last_frame = frame
            if duration_s is None:
                est_step = _frame_duration(last_frame, est_step)
    except VideoAssemblyError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _fail(f"Failed to decode video {clip_path}: {exc}") from exc
    return duration_s, est_step, list(collected)


def _resample_window(
    collected: list[tuple[float, bytes]],
    *,
    tail: bool,
    duration_s: float,
    overlap: float,
    sample_fps: float,
    est_step: float,
) -> tuple[float, list[float], list[list[float]]]:
    step = 1.0 / sample_fps
    window_start = max(0.0, duration_s - overlap) if tail else 0.0
    window_end = duration_s if tail else overlap
    # An in-window target can have its nearest frame outside the overlap.
    collected = [f for f in collected if window_start - _EPS <= f[0] <= window_end + _EPS]
    if not collected:
        raise _fail("No video frame starts inside the requested overlap.")
    count = max(1, int(math.floor(overlap * sample_fps + _EPS)) + 1)
    targets = [t for k in range(count) if (t := window_start + k * step) <= window_end + _EPS]
    if tail:
        max_t = max(collected[-1][0] + 0.5 * est_step, window_start)
        targets = [t for t in targets if t <= max_t]
    if not targets:
        targets = [window_start]

    times: list[float] = []
    frames: list[list[float]] = []
    cursor = 0
    last_idx = len(collected) - 1
    for target in targets:
        while cursor < last_idx and abs(collected[cursor + 1][0] - target) <= abs(
            collected[cursor][0] - target
        ):
            cursor += 1
        times.append(collected[cursor][0])
        frames.append(list(collected[cursor][1]))
    return window_start, times, frames


def _sample_window_frames(
    clip_path: Path,
    *,
    tail: bool,
    overlap: float,
    sample_fps: float,
) -> tuple[float, float, list[float], list[list[float]]]:
    """Return ``(duration_s, window_start_s, timestamps_s, luma_frames)`` for one clip."""
    duration_s, est_step, collected = _decode_window(
        clip_path, tail=tail, overlap=overlap, sample_fps=sample_fps
    )
    if not collected:
        raise _fail(f"No decodable video frames found in {clip_path}.")
    if duration_s is None:
        duration_s = collected[-1][0] + est_step
        _check_duration(duration_s, overlap=overlap, sample_fps=sample_fps, clip_path=clip_path)
    window_start, times, frames = _resample_window(
        collected,
        tail=tail,
        duration_s=duration_s,
        overlap=overlap,
        sample_fps=sample_fps,
        est_step=est_step,
    )
    return duration_s, window_start, times, frames


def _normalize_and_grad_python(
    frames: list[list[float]],
) -> tuple[list[list[float]], list[list[float]]]:
    norms: list[list[float]] = []
    grads: list[list[float]] = []
    columns = [(max(x - 1, 0), min(x + 1, _SAMPLE_W - 1)) for x in range(_SAMPLE_W)]
    for pixels in frames:
        mean = sum(pixels) / _PIXELS
        var = sum((p - mean) * (p - mean) for p in pixels) / _PIXELS
        std = math.sqrt(var)
        norms.append([(p - mean) / std for p in pixels] if std > _EPS else [0.0] * _PIXELS)

        grad = [0.0] * _PIXELS
        for y in range(_SAMPLE_H):
            row = y * _SAMPLE_W
            up = max(y - 1, 0) * _SAMPLE_W
            down = min(y + 1, _SAMPLE_H - 1) * _SAMPLE_W
            for x, (left, right) in enumerate(columns):
                gx = pixels[row + right] - pixels[row + left]
                gy = pixels[down + x] - pixels[up + x]
                grad[row + x] = math.hypot(gx, gy)
        grads.append(grad)
    return norms, grads


def _score_matrix_python(
    frames_a: list[list[float]], frames_b: list[list[float]]
) -> list[list[float]]:
    norm_a, grad_a = _normalize_and_grad_python(frames_a)
    norm_b, grad_b = _normalize_and_grad_python(frames_b)
    n_a, n_b = len(frames_a), len(frames_b)

    norm_mad = [[0.0] * n_b for _ in range(n_a)]
    grad_mad = [[0.0] * n_b for _ in range(n_a)]
    max_grad = 0.0
    for i in range(n_a):
        na, ga = norm_a[i], grad_a[i]
        for j in range(n_b):
            nb, gb = norm_b[j], grad_b[j]
            nm = sum(abs(x - y) for x, y in zip(na, nb, strict=True)) / _PIXELS
            gm = sum(abs(x - y) for x, y in zip(ga, gb, strict=True)) / _PIXELS
            norm_mad[i][j] = nm
            grad_mad[i][j] = gm
            if gm > max_grad:
                max_grad = gm

    scores: list[list[float]] = []
    for i in range(n_a):
        row: list[float] = []
        for j in range(n_b):
            grad_term = grad_mad[i][j] / max_grad if max_grad > _EPS else 0.0
            row.append(_NORM_WEIGHT * (0.5 * norm_mad[i][j]) + _GRAD_WEIGHT * grad_term)
        scores.append(row)
    return scores


def _score_matrix_numpy(
    np: Any, frames_a: list[list[float]], frames_b: list[list[float]]
) -> list[list[float]]:
    def _prep(frames: list[list[float]]) -> tuple[Any, Any]:
        arr = np.asarray(frames, dtype=np.float64).reshape(-1, _SAMPLE_H, _SAMPLE_W)
        mean = arr.mean(axis=(1, 2), keepdims=True)
        std = arr.std(axis=(1, 2), keepdims=True)
        safe_std = np.where(std > _EPS, std, 1.0)
        norm = np.where(std > _EPS, (arr - mean) / safe_std, 0.0).reshape(-1, _PIXELS)

        left = np.concatenate([arr[:, :, :1], arr[:, :, :-1]], axis=2)
        right = np.concatenate([arr[:, :, 1:], arr[:, :, -1:]], axis=2)
        up = np.concatenate([arr[:, :1, :], arr[:, :-1, :]], axis=1)
        down = np.concatenate([arr[:, 1:, :], arr[:, -1:, :]], axis=1)
        grad = np.hypot(right - left, down - up).reshape(-1, _PIXELS)
        return norm, grad

    norm_a, grad_a = _prep(frames_a)
    norm_b, grad_b = _prep(frames_b)
    n_a, n_b = len(frames_a), len(frames_b)
    norm_mad = np.empty((n_a, n_b), dtype=np.float64)
    grad_mad = np.empty((n_a, n_b), dtype=np.float64)
    for i in range(0, n_a, _BLOCK):
        na_blk = norm_a[i : i + _BLOCK, None, :]
        ga_blk = grad_a[i : i + _BLOCK, None, :]
        for j in range(0, n_b, _BLOCK):
            nb_blk = norm_b[None, j : j + _BLOCK, :]
            gb_blk = grad_b[None, j : j + _BLOCK, :]
            norm_mad[i : i + _BLOCK, j : j + _BLOCK] = np.abs(na_blk - nb_blk).mean(axis=2)
            grad_mad[i : i + _BLOCK, j : j + _BLOCK] = np.abs(ga_blk - gb_blk).mean(axis=2)
    max_grad = float(grad_mad.max())
    grad_term = grad_mad / max_grad if max_grad > _EPS else np.zeros_like(grad_mad)
    scores = _NORM_WEIGHT * (0.5 * norm_mad) + _GRAD_WEIGHT * grad_term
    return [[float(v) for v in row] for row in scores.tolist()]


def compute_score_matrix(
    frames_a: list[list[float]], frames_b: list[list[float]], *, use_numpy: bool = True
) -> list[list[float]]:
    """Compute candidate seam difference matrix using optional NumPy or pure Python."""
    if use_numpy:
        np = _import_numpy()
        if np is not None:
            return _score_matrix_numpy(np, frames_a, frames_b)
    return _score_matrix_python(frames_a, frames_b)


def find_video_seam(
    clip_a: Path,
    clip_b: Path,
    *,
    overlap: float,
    max_score: float = DEFAULT_MAX_SCORE,
    sample_fps: float = DEFAULT_SAMPLE_FPS,
    use_numpy: bool = True,
) -> SeamResult:
    """Find the lowest-difference cut point inside the overlap window of two clips."""
    overlap_s = _require_finite_float(
        "overlap", overlap, low=0.0, high=MAX_OVERLAP_S, open_low=True
    )
    max_score_f = _require_finite_float("max_score", max_score, low=0.0, high=1.0, open_low=True)
    sample_fps_f = _require_finite_float(
        "sample_fps", sample_fps, low=MIN_SAMPLE_FPS, high=MAX_SAMPLE_FPS, open_low=False
    )
    # The score matrix compares every pair, even when NumPy is unavailable.
    if overlap_s * sample_fps_f > MAX_SAMPLE_INTERVALS:
        raise _fail(
            f"overlap × sample_fps must be at most {MAX_SAMPLE_INTERVALS}.",
            hint="Reduce the overlap or the sampling rate.",
        )
    path_a = _require_file("clip_a", clip_a)
    path_b = _require_file("clip_b", clip_b)

    _dur_a, a_from, times_a, frames_a = _sample_window_frames(
        path_a, tail=True, overlap=overlap_s, sample_fps=sample_fps_f
    )
    _dur_b, _b_from, times_b, frames_b = _sample_window_frames(
        path_b, tail=False, overlap=overlap_s, sample_fps=sample_fps_f
    )

    scores = compute_score_matrix(frames_a, frames_b, use_numpy=use_numpy)
    best_i, best_j = 0, 0
    best_key: tuple[float, float, float] | None = None
    best_score = math.inf
    for i, row in enumerate(scores):
        for j, score in enumerate(row):
            drift = times_b[j] - (times_a[i] - a_from)
            key = (score, abs(drift), -times_a[i])
            if best_key is None or key < best_key:
                best_key = key
                best_score = score
                best_i, best_j = i, j

    cut_a = times_a[best_i]
    cut_b = times_b[best_j]
    drift = cut_b - (cut_a - a_from)
    nominal_idx = min(len(times_a), len(times_b)) - 1
    nominal_score = scores[nominal_idx][nominal_idx]

    if best_score > max_score_f:
        raise _fail(
            f"No usable seam found within overlap {overlap_s:.3f}s "
            f"(best_score={best_score:.4f} > max_score={max_score_f:.4f}; "
            f"cut_a={cut_a:.3f}s, cut_b={cut_b:.3f}s, drift={drift:+.3f}s).",
            hint=(
                "Verify the two clips overlap over the requested window, or pass a higher "
                "--max-score if you still want to inspect the closest match."
            ),
        )

    return SeamResult(
        clip_a=path_a,
        clip_b=path_b,
        overlap=overlap_s,
        a_from=a_from,
        cut_a=cut_a,
        cut_b=cut_b,
        drift=drift,
        score=best_score,
        nominal_score=nominal_score,
        max_score=max_score_f,
        sample_fps=sample_fps_f,
        frames_a=len(frames_a),
        frames_b=len(frames_b),
    )
