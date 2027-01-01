"""Trim or loop delivered audio bytes to a requested duration and encode as MP3 or WAV (#1539)."""

from __future__ import annotations

import importlib.util
import io
import math
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any, Literal

from gflow_cli.errors import Charged, ConfigurationError

AudioOutputFormat = Literal["mp3", "wav"]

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
    encoded, delivered, _ = fit_audio_with_duration(
        raw_audio,
        target_seconds,
        loop=loop,
        output_format="mp3",
        charged="yes",
        probe_duration=False,
    )
    return encoded, delivered


def fit_audio(
    raw_audio: bytes,
    target_seconds: float,
    *,
    start_seconds: float = 0.0,
    loop: bool = True,
    output_format: AudioOutputFormat = "mp3",
    charged: Charged = "yes",
) -> tuple[bytes, float]:
    """Trim or loop *raw_audio* from *start_seconds* into *output_format*."""
    encoded, delivered, _ = fit_audio_with_duration(
        raw_audio,
        target_seconds,
        start_seconds=start_seconds,
        loop=loop,
        output_format=output_format,
        charged=charged,
    )
    return encoded, delivered


def fit_audio_with_duration(
    raw_audio: bytes,
    target_seconds: float,
    *,
    start_seconds: float = 0.0,
    loop: bool = True,
    output_format: AudioOutputFormat = "mp3",
    charged: Charged = "yes",
    probe_duration: bool = True,
) -> tuple[bytes, float, float | None]:
    """Trim/loop *raw_audio* from *start_seconds*; return ``(bytes, delivered_s, full_s)``."""
    _validate_start(start_seconds)
    if importlib.util.find_spec("av") is not None:
        return _fit_with_pyav(
            raw_audio,
            target_seconds,
            start_seconds=start_seconds,
            loop=loop,
            output_format=output_format,
            charged=charged,
        )
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is not None:
        return _fit_with_ffmpeg(
            ffmpeg,
            raw_audio,
            target_seconds,
            start_seconds=start_seconds,
            loop=loop,
            output_format=output_format,
            charged=charged,
            probe_duration=probe_duration,
        )
    require_audio_transcoder()
    raise AssertionError("unreachable")  # pragma: no cover


def _validate_start(start_seconds: float) -> None:
    if isinstance(start_seconds, bool) or not math.isfinite(start_seconds) or start_seconds < 0:
        raise ConfigurationError(
            f"start must be a finite number of 0 or more, not {start_seconds!r}.",
            charged="no",
            remediation_hint="Set start to 0 or a positive offset in seconds.",
        )


def _samples(frame: Any) -> bytes:
    """The frame's audio only: FFmpeg pads the plane past ``samples``."""
    return bytes(frame.planes[0])[: frame.samples * _BYTES_PER_FRAME]


def _decode_pcm_pyav(_av: Any, raw_audio: bytes, *, charged: Charged) -> bytes:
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
            charged=charged,
            remediation_hint="Retry the plan; check that the downloaded clip is valid audio.",
        ) from exc
    pcm = b"".join(pcm_chunks)
    if not pcm:
        raise ConfigurationError(
            "Audio source returned empty audio frames.",
            charged=charged,
            remediation_hint="Run the plan again.",
        )
    return pcm


def _fit_with_pyav(
    raw_audio: bytes,
    target_seconds: float,
    *,
    start_seconds: float = 0.0,
    loop: bool = True,
    output_format: AudioOutputFormat = "mp3",
    charged: Charged = "yes",
) -> tuple[bytes, float, float]:
    import av

    _av: Any = av
    pcm = _decode_pcm_pyav(_av, raw_audio, charged=charged)
    total_frames = len(pcm) // _BYTES_PER_FRAME
    total_seconds = total_frames / _SAMPLE_RATE
    full_seconds = round(total_seconds, 3)
    if start_seconds > 0 and start_seconds >= total_seconds:
        raise ConfigurationError(
            f"Requested start ({start_seconds:g} s) is past the end of the audio "
            f"({full_seconds:g} s).",
            charged=charged,
            remediation_hint=f"Choose a start time below {full_seconds:g} s.",
        )
    start_frame = round(start_seconds * _SAMPLE_RATE) if start_seconds > 0 else 0
    if start_seconds > 0 and start_frame >= total_frames:
        raise ConfigurationError(
            f"Requested start ({start_seconds:g} s) is past the end of the audio "
            f"({full_seconds:g} s).",
            charged=charged,
            remediation_hint=f"Choose a start time below {full_seconds:g} s.",
        )
    sliced = pcm[start_frame * _BYTES_PER_FRAME :]
    target_frames = max(1, round(target_seconds * _SAMPLE_RATE))
    if not loop:
        target_frames = min(target_frames, max(1, len(sliced) // _BYTES_PER_FRAME))
    fitted = _slice_or_loop_pcm(sliced, target_frames * _BYTES_PER_FRAME)
    encoded = (
        _encode_pcm_to_wav(fitted)
        if output_format == "wav"
        else _encode_pcm_to_mp3(_av, fitted, target_frames)
    )
    return encoded, round(target_frames / _SAMPLE_RATE, 3), full_seconds


def _slice_or_loop_pcm(pcm: bytes, target_bytes: int) -> bytes:
    if len(pcm) >= target_bytes:
        return pcm[:target_bytes]
    repeats = (target_bytes // len(pcm)) + 1
    return (pcm * repeats)[:target_bytes]


def _encode_pcm_to_wav(pcm: bytes) -> bytes:
    out_buf = io.BytesIO()
    with wave.open(out_buf, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(_SAMPLE_RATE)
        wav.writeframes(pcm)
    return out_buf.getvalue()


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


def _probe_duration_ffprobe(src: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        return None
    proc = subprocess.run(  # noqa: S603 - fixed argv, ffprobe resolved via shutil.which
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(src),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        return None
    try:
        value = float(proc.stdout.strip())
    except ValueError:
        return None
    return round(value, 3) if math.isfinite(value) and value >= 0 else None


def _ffmpeg_cmd(
    ffmpeg: str,
    src: Path,
    dst: Path,
    target_seconds: float,
    *,
    start_seconds: float,
    loop: bool,
    output_format: AudioOutputFormat,
) -> list[str]:
    seek_args = ("-ss", f"{start_seconds:.3f}") if start_seconds > 0 else ()
    codec_args = (
        ("-c:a", "pcm_s16le") if output_format == "wav" else ("-c:a", "libmp3lame", "-q:a", "2")
    )
    return [
        ffmpeg,
        "-y",
        "-v",
        "error",
        *(("-stream_loop", "-1") if loop else ("-progress", "pipe:1")),
        "-i",
        str(src),
        *seek_args,
        "-t",
        f"{target_seconds:.3f}",
        "-vn",
        "-ar",
        str(_SAMPLE_RATE),
        "-ac",
        "2",
        *codec_args,
        str(dst),
    ]


def _slice_ffmpeg_segment(
    ffmpeg: str,
    src: Path,
    segment: Path,
    start_seconds: float,
    *,
    charged: Charged,
) -> None:
    """Trim *src* from *start_seconds* into an unlooped PCM WAV segment so looping matches PyAV."""
    proc = subprocess.run(  # noqa: S603 - fixed argv, ffmpeg resolved via shutil.which
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-ss",
            f"{start_seconds:.3f}",
            "-vn",
            "-ar",
            str(_SAMPLE_RATE),
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(segment),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0 or not segment.is_file():
        raise ConfigurationError(
            f"ffmpeg could not trim the audio from {start_seconds:g} s (exit {proc.returncode}).",
            charged=charged,
            remediation_hint="Install `gflow-cli[chain]` or verify ffmpeg support.",
        )
    try:
        with wave.open(str(segment), "rb") as wav:
            frames = wav.getnframes()
    except (OSError, wave.Error, EOFError):
        frames = 0
    if frames <= 0:
        raise ConfigurationError(
            f"Requested start ({start_seconds:g} s) is past the end of the audio.",
            charged=charged,
            remediation_hint="Choose a smaller start time within the song.",
        )


def _fit_with_ffmpeg(
    ffmpeg: str,
    raw_audio: bytes,
    target_seconds: float,
    *,
    start_seconds: float = 0.0,
    loop: bool = True,
    output_format: AudioOutputFormat = "mp3",
    charged: Charged = "yes",
    probe_duration: bool = True,
) -> tuple[bytes, float, float | None]:
    with tempfile.TemporaryDirectory(prefix="gflow-music-") as tmp:
        root = Path(tmp)
        src = root / "source.audio"
        dst = root / f"fitted.{output_format}"
        src.write_bytes(raw_audio)
        full_seconds = (
            _probe_duration_ffprobe(src) if (probe_duration or start_seconds > 0) else None
        )
        if start_seconds > 0 and full_seconds is not None and start_seconds >= full_seconds:
            raise ConfigurationError(
                f"Requested start ({start_seconds:g} s) is past the end of the audio "
                f"({full_seconds:g} s).",
                charged=charged,
                remediation_hint=f"Choose a start time below {full_seconds:g} s.",
            )
        encode_src = src
        encode_start = start_seconds
        if start_seconds > 0 and loop:
            # Trim first without looping so looping repeats only the selected tail (matching PyAV).
            encode_src = root / "segment.wav"
            _slice_ffmpeg_segment(ffmpeg, src, encode_src, start_seconds, charged=charged)
            encode_start = 0.0
        proc = subprocess.run(  # noqa: S603 - fixed argv, ffmpeg resolved via shutil.which
            _ffmpeg_cmd(
                ffmpeg,
                encode_src,
                dst,
                target_seconds,
                start_seconds=encode_start,
                loop=loop,
                output_format=output_format,
            ),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0 or not dst.is_file():
            raise ConfigurationError(
                f"ffmpeg could not trim/encode the audio (exit {proc.returncode}).",
                charged=charged,
                remediation_hint="Install `gflow-cli[chain]` or verify ffmpeg support.",
            )
        delivered = target_seconds if loop else _encoded_seconds(proc.stdout, target_seconds)
        if start_seconds > 0 and not loop and delivered <= 0:
            raise ConfigurationError(
                f"Requested start ({start_seconds:g} s) is past the end of the audio.",
                charged=charged,
                remediation_hint="Choose a smaller start time within the song.",
            )
        return dst.read_bytes(), round(delivered, 3), full_seconds


def _encoded_seconds(progress: str, target_seconds: float) -> float:
    """The last ``out_time_us`` ffmpeg's ``-progress`` reported, capped at *target_seconds*."""
    times = [
        line.split("=", 1)[1] for line in progress.splitlines() if line.startswith("out_time_us=")
    ]
    measured = times[-1] if times else ""
    return min(target_seconds, int(measured) / 1_000_000) if measured.isdigit() else target_seconds
