"""Word-level timing sidecar (``words/1``) helpers for ``gflow voice tts --timings`` (#2102)."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import secrets
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from gflow_cli.errors import Charged, ConfigurationError, VideoAssemblyError, WireFormatError
from gflow_cli.services.video_assembly import publish_output

SCHEMA_VERSION = "words/1"
TimingSource = Literal["native", "aligned"]

_TIMINGS_ROUTE = "voice.tts.timings"


@dataclass(frozen=True)
class WordTiming:
    """One spoken token timed in integer milliseconds from the start of the audio."""

    text: str
    start_ms: int
    end_ms: int


def sidecar_path_for(out_file: Path) -> Path:
    """Return the sidecar path written beside *out_file* (``<out_file>.words.json``)."""
    return out_file.with_name(f"{out_file.name}.words.json")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_utf8(text: str, detail: str) -> None:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise WireFormatError(detail=detail, route=_TIMINGS_ROUTE) from None


def validate_word_timings(words: Sequence[WordTiming], duration_ms: int) -> None:
    """Validate the ``words/1`` invariants shared by all providers."""
    if not _is_int(duration_ms) or duration_ms < 0:
        raise WireFormatError(
            detail="Audio duration must be a non-negative integer millisecond value.",
            route=_TIMINGS_ROUTE,
        )
    if not words:
        raise WireFormatError(
            detail="Provider returned no word-level timings.",
            route=_TIMINGS_ROUTE,
        )
    prev_start = 0
    for idx, word in enumerate(words):
        if not isinstance(cast(object, word.text), str) or not word.text.strip():
            raise WireFormatError(
                detail=f"Word timing at index {idx} has empty text.",
                route=_TIMINGS_ROUTE,
            )
        _require_utf8(word.text, f"Word timing at index {idx} is not valid UTF-8 text.")
        if not (_is_int(word.start_ms) and _is_int(word.end_ms)):
            raise WireFormatError(
                detail=f"Word timing at index {idx} must use integer milliseconds.",
                route=_TIMINGS_ROUTE,
            )
        if word.start_ms < 0 or word.end_ms < word.start_ms:
            raise WireFormatError(
                detail=f"Word timing at index {idx} has out-of-range boundaries.",
                route=_TIMINGS_ROUTE,
            )
        if word.start_ms < prev_start:
            raise WireFormatError(
                detail=f"Word timing at index {idx} moves backwards in time.",
                route=_TIMINGS_ROUTE,
            )
        prev_start = word.start_ms


def _to_ms(value: object, idx: int, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WireFormatError(
            detail=f"Alignment {field} at index {idx} is not a finite number.",
            route=_TIMINGS_ROUTE,
        )
    try:
        seconds = float(value)
        scaled = seconds * 1000
    except OverflowError:
        raise WireFormatError(
            detail=f"Alignment {field} at index {idx} overflows millisecond range.",
            route=_TIMINGS_ROUTE,
        ) from None
    if not (math.isfinite(seconds) and math.isfinite(scaled)):
        raise WireFormatError(
            detail=f"Alignment {field} at index {idx} is not a finite number.",
            route=_TIMINGS_ROUTE,
        )
    if seconds < 0:
        raise WireFormatError(
            detail=f"Alignment {field} at index {idx} is negative.",
            route=_TIMINGS_ROUTE,
        )
    return round(scaled)


def _alignment_character(value: object, idx: int) -> str:
    if not isinstance(value, str):
        raise WireFormatError(
            detail=f"Alignment character at index {idx} is not a string.",
            route=_TIMINGS_ROUTE,
        )
    _require_utf8(value, f"Alignment character at index {idx} is not valid UTF-8 text.")
    return value


def _alignment_times(
    raw_start: object, raw_end: object, idx: int, previous: tuple[int, int]
) -> tuple[int, int]:
    start = _to_ms(raw_start, idx, "start")
    end = _to_ms(raw_end, idx, "end")
    if end < start:
        raise WireFormatError(
            detail=f"Alignment end precedes start at index {idx}.",
            route=_TIMINGS_ROUTE,
        )
    if start < previous[0] or end < previous[1]:
        raise WireFormatError(
            detail=f"Alignment timestamps move backward at index {idx}.",
            route=_TIMINGS_ROUTE,
        )
    return start, end


def words_from_character_alignment(
    characters: Sequence[object],
    starts_s: Sequence[object],
    ends_s: Sequence[object],
) -> tuple[WordTiming, ...]:
    """Group ElevenLabs character alignment arrays into script word tokens."""
    if not (len(characters) == len(starts_s) == len(ends_s)) or not characters:
        raise WireFormatError(
            detail="Character alignment arrays are missing or have mismatched lengths.",
            route=_TIMINGS_ROUTE,
        )
    words: list[WordTiming] = []
    buf: list[str] = []
    token_start = 0
    token_end = 0
    previous = (0, 0)
    for idx, (ch, raw_start, raw_end) in enumerate(zip(characters, starts_s, ends_s, strict=True)):
        previous = _alignment_times(raw_start, raw_end, idx, previous)
        start_ms, end_ms = previous
        character = _alignment_character(ch, idx)
        if character.isspace() or character == "":
            if buf:
                words.append(WordTiming("".join(buf), token_start, token_end))
                buf = []
            continue
        if not buf:
            token_start = start_ms
        buf.append(character)
        token_end = end_ms
    if buf:
        words.append(WordTiming("".join(buf), token_start, token_end))
    if not words:
        raise WireFormatError(
            detail="Character alignment contained no spoken word tokens.",
            route=_TIMINGS_ROUTE,
        )
    return tuple(words)


def audio_duration_ms(audio_bytes: bytes, media_type: str) -> int:
    """Measure playable audio, including silence after the last spoken word."""
    if "wav" in media_type.lower() or audio_bytes[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as wav:
                rate = wav.getframerate()
                if rate > 0:
                    return round(wav.getnframes() * 1000 / rate)
        except (wave.Error, EOFError, ValueError):
            pass
    try:
        import av

        with av.open(io.BytesIO(audio_bytes), mode="r", format="mp3") as container:
            seconds = sum(frame.samples / frame.sample_rate for frame in container.decode(audio=0))
            if seconds > 0:
                return round(seconds * 1000)
    except (ImportError, OSError, ValueError, IndexError, ZeroDivisionError):
        pass
    raise WireFormatError(
        detail="Could not measure audio duration for word timings.", route=_TIMINGS_ROUTE
    )


def infer_language(voice: str | None, provider: str) -> str:
    """Infer a BCP-47 primary language subtag from the provider voice ID, else ``'und'``."""
    if provider == "edge" and voice:
        primary = voice.split("-", 1)[0].strip().lower()
        if primary.isalpha() and 2 <= len(primary) <= 3:
            return primary
    return "und"


def build_sidecar_document(
    *,
    out_file: Path,
    audio_bytes: bytes,
    duration_ms: int,
    language: str,
    provider: str,
    source: TimingSource,
    words: Sequence[WordTiming],
) -> dict[str, Any]:
    """Validate and build the ``words/1`` JSON sidecar document."""
    validate_word_timings(words, duration_ms)
    return {
        "schema": SCHEMA_VERSION,
        "audio": {
            "file": out_file.name,
            "duration_ms": duration_ms,
            "sha256": hashlib.sha256(audio_bytes).hexdigest(),
        },
        "language": language or "und",
        "provider": provider,
        "source": source,
        "words": [{"text": w.text, "start_ms": w.start_ms, "end_ms": w.end_ms} for w in words],
    }


def write_sidecar_atomic(
    path: Path,
    document: dict[str, Any],
    *,
    charged: Charged = "no",
    saved_audio: Path | None = None,
) -> None:
    """Write the ``words/1`` sidecar atomically without overwriting an existing file."""
    temporary: Path | None = None
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        payload = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        candidate = path.with_name(f".words-{secrets.token_hex(8)}.tmp")
        fd = os.open(candidate, flags, 0o666)
        temporary = candidate
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        publish_output(temporary, path)
    except (OSError, UnicodeEncodeError, VideoAssemblyError) as exc:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        saved_note = f" (audio was saved to {saved_audio})" if saved_audio is not None else ""
        hint = (
            "Ensure the output directory is writable and no existing timings file blocks it; "
            f"the audio at {saved_audio} was kept, so remove or rename it before re-running."
            if saved_audio is not None
            else "Ensure the output directory is writable and no existing timings file blocks it."
        )
        raise ConfigurationError(
            f"Could not write word-timings sidecar: {path}{saved_note}",
            charged=charged,
            next_action="reconcile" if charged != "no" else "none",
            remediation_hint=hint,
        ) from exc
