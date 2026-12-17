"""Trim or loop delivered audio bytes to a requested duration and encode as MP3 (#1539)."""

from __future__ import annotations

import importlib.util
import io
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from gflow_cli.errors import ConfigurationError

_SAMPLE_RATE = 48_000
_BYTES_PER_FRAME = 4  # stereo signed 16-bit PCM (2 channels * 2 bytes)
_MP3_FRAME_SAMPLES = 1152


def has_audio_transcoder() -> bool:
    """Whether PyAV (``av``) or ``ffmpeg`` is available for trimming/looping audio."""
    return importlib.util.find_spec("av") is not None or shutil.which("ffmpeg") is not None


def require_audio_transcoder() -> None:
    """Fail pre-submit when neither PyAV nor ``ffmpeg`` is installed."""
    if has_audio_transcoder():
        return
    raise ConfigurationError(
        "Audio trimming requires PyAV (`gflow-cli[chain]`) or `ffmpeg` on PATH.",
        charged="no",
        remediation_hint='Install PyAV with `pip install "gflow-cli[chain]"` or install `ffmpeg`.',
    )


def fit_audio_to_mp3(
    raw_audio: bytes, target_seconds: float, *, loop: bool = True
) -> tuple[bytes, float]:
    """Trim or loop *raw_audio* to *target_seconds* and return ``(mp3_bytes, delivered_s)``.

    With ``loop=False`` shorter audio is kept at its measured length, never repeated.
    """
    if importlib.util.find_spec("av") is not None:
        return _fit_with_pyav(raw_audio, target_seconds, loop=loop)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is not None:
        return _fit_with_ffmpeg(ffmpeg, raw_audio, target_seconds, loop=loop)
    require_audio_transcoder()
    raise AssertionError("unreachable")  # pragma: no cover


def _samples(frame: Any) -> bytes:
    """The frame's audio only: FFmpeg pads the plane past ``samples``."""
    return bytes(frame.planes[0])[: frame.samples * _BYTES_PER_FRAME]


def _fit_with_pyav(
    raw_audio: bytes, target_seconds: float, *, loop: bool = True
) -> tuple[bytes, float]:
    import av

    _av: Any = av
    pcm_chunks: list[bytes] = []
    resampler = _av.AudioResampler(format="s16", layout="stereo", rate=_SAMPLE_RATE)
    try:
        with _av.open(io.BytesIO(raw_audio), mode="r") as container:
            audio_streams = [s for s in container.streams if s.type == "audio"]
            if not audio_streams:
                raise ValueError("no audio stream found")
            for frame in container.decode(audio_streams[0]):
                for resampled in resampler.resample(frame):
                    pcm_chunks.append(_samples(resampled))
            for resampled in resampler.resample(None):
                pcm_chunks.append(_samples(resampled))
    except Exception as exc:  # noqa: BLE001 - wrap PyAV/FFmpegError cleanly
        raise ConfigurationError(
            f"Could not decode the audio ({type(exc).__name__}).",
            charged="yes",
            remediation_hint="Retry the plan; check that the downloaded clip is valid audio.",
        ) from exc

    pcm = b"".join(pcm_chunks)
    if not pcm:
        raise ConfigurationError(
            "Audio source returned empty audio frames.",
            charged="yes",
            remediation_hint="Run the plan again.",
        )
    target_frames = max(1, round(target_seconds * _SAMPLE_RATE))
    if not loop:
        target_frames = min(target_frames, max(1, len(pcm) // _BYTES_PER_FRAME))
    fitted = _slice_or_loop_pcm(pcm, target_frames * _BYTES_PER_FRAME)
    mp3_bytes = _encode_pcm_to_mp3(_av, fitted, target_frames)
    return mp3_bytes, round(target_frames / _SAMPLE_RATE, 3)


def _slice_or_loop_pcm(pcm: bytes, target_bytes: int) -> bytes:
    if len(pcm) >= target_bytes:
        return pcm[:target_bytes]
    repeats = (target_bytes // len(pcm)) + 1
    return (pcm * repeats)[:target_bytes]


def _encode_pcm_to_mp3(_av: Any, pcm: bytes, total_frames: int) -> bytes:
    out_buf = io.BytesIO()
    with _av.open(out_buf, mode="w", format="mp3") as out_container:
        stream = out_container.add_stream("mp3", rate=_SAMPLE_RATE)
        pts = 0
        offset = 0
        while pts < total_frames:
            n_samples = min(_MP3_FRAME_SAMPLES, total_frames - pts)
            n_bytes = n_samples * _BYTES_PER_FRAME
            frame = _av.AudioFrame(format="s16", layout="stereo", samples=n_samples)
            frame.sample_rate = _SAMPLE_RATE
            frame.pts = pts
            frame.planes[0].update(pcm[offset : offset + n_bytes])
            for packet in stream.encode(frame):
                out_container.mux(packet)
            pts += n_samples
            offset += n_bytes
        for packet in stream.encode(None):
            out_container.mux(packet)
    return out_buf.getvalue()


def _fit_with_ffmpeg(
    ffmpeg: str, raw_audio: bytes, target_seconds: float, *, loop: bool = True
) -> tuple[bytes, float]:
    with tempfile.TemporaryDirectory(prefix="gflow-music-") as tmp:
        root = Path(tmp)
        src = root / "source.audio"
        dst = root / "fitted.mp3"
        src.write_bytes(raw_audio)
        proc = subprocess.run(  # noqa: S603 - fixed argv, ffmpeg resolved via shutil.which
            [
                ffmpeg,
                "-y",
                "-v",
                "error",
                # looping, or reporting the encoded length on stdout instead
                *(("-stream_loop", "-1") if loop else ("-progress", "pipe:1")),
                "-i",
                str(src),
                "-t",
                f"{target_seconds:.3f}",
                "-vn",
                "-ar",
                str(_SAMPLE_RATE),
                "-ac",
                "2",
                "-c:a",
                "libmp3lame",
                "-q:a",
                "2",
                str(dst),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0 or not dst.is_file():
            raise ConfigurationError(
                f"ffmpeg could not trim/encode the audio (exit {proc.returncode}).",
                charged="yes",
                remediation_hint="Install `gflow-cli[chain]` or verify ffmpeg libmp3lame support.",
            )
        delivered = target_seconds if loop else _encoded_seconds(proc.stdout, target_seconds)
        return dst.read_bytes(), round(delivered, 3)


def _encoded_seconds(progress: str, target_seconds: float) -> float:
    """The last ``out_time_us`` ffmpeg's ``-progress`` reported, capped at *target_seconds*."""
    times = [
        line.split("=", 1)[1] for line in progress.splitlines() if line.startswith("out_time_us=")
    ]
    measured = times[-1] if times else ""
    return min(target_seconds, int(measured) / 1_000_000) if measured.isdigit() else target_seconds
