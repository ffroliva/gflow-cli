"""The sound plan and the provenance of a delivered sound, as data (#1797).

Pure domain: no file, network or provider I/O. A provider's own limits (ElevenLabs'
0.5 to 30 s range) live in its adapter, so a source with other limits fits the same plan.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal, NoReturn, cast

from gflow_cli.errors import ConfigurationError

# "pending" is only ever in manifest.json: a sound paid for and saved as .part, not renamed yet
SoundStatus = Literal["made", "kept", "planned", "skipped", "failed", "pending"]
AudioFormat = Literal["mp3", "wav"]

SUPPORTED_SOURCES = ("elevenlabs", "flow-music", "openverse")
SUPPORTED_FORMATS: tuple[AudioFormat, ...] = ("mp3", "wav")

_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
# File names stop at 255 bytes; a paid attempt is saved as <id>.<attempt>.mp3.part (+32).
_MAX_ID_LENGTH = 200
_SOUND_FIELDS = frozenset({"id", "prompt", "seconds", "influence", "source", "start", "format"})
_PLAN_FIELDS = frozenset({"out", "sounds"})
_REQUIRED_PROVENANCE_KEYS = frozenset(
    {
        "source",
        "prompt",
        "licence",
        "attribution",
        "cost",
        "requested_seconds",
        "delivered_seconds",
        "public_url",
        "estimated_cost",
    }
)


@dataclass(frozen=True)
class Sound:
    """One sound to obtain: what to ask for and how long it is."""

    id: str
    prompt: str
    seconds: float
    influence: float | None = None  # how literally the generator follows the prompt, 0 to 1
    source: str = "elevenlabs"
    start: float = 0.0  # offset (seconds) into the complete song (flow-music only)
    format: AudioFormat | None = None  # output format (flow-music supports "mp3" or "wav")

    @property
    def effective_format(self) -> AudioFormat:
        return self.format or "mp3"

    @property
    def file(self) -> str:
        return f"{self.id}.{self.effective_format}"

    def full_file_name(self, ext: str) -> str:
        """File name for the untouched complete song saved beside the trimmed cut."""
        return f"{self.id}.full.{ext.lstrip('.')}"


@dataclass(frozen=True)
class SoundPlan:
    out: str  # the output folder, relative to the plan file
    sounds: tuple[Sound, ...]


@dataclass(frozen=True)
class Cost:
    amount: int
    unit: str


@dataclass(frozen=True)
class Provenance:
    """The record every audio source returns with its file."""

    source: str
    prompt: str
    licence: str
    attribution: str
    cost: Cost | None
    requested_seconds: float
    delivered_seconds: float
    public_url: str | None
    # What the run expected to be charged; with ``cost`` None it is the only figure there is.
    estimated_cost: int | None = None
    # Optional Flow Music metadata (#2370); omitted from ``payload()`` when ``None``.
    clip_id: str | None = None
    audio_url: str | None = None
    wav_url: str | None = None
    full_file: str | None = None
    full_duration_seconds: float | None = None
    full_sha256: str | None = None
    title: str | None = None
    model: str | None = None
    lyrics: str | None = None
    generated_at: str | None = None
    start: float | None = None

    def payload(self) -> dict[str, Any]:
        raw = asdict(self)
        return {k: v for k, v in raw.items() if k in _REQUIRED_PROVENANCE_KEYS or v is not None}


def parse_sound_plan(data: Mapping[str, Any]) -> SoundPlan:
    """The plan from a parsed TOML mapping, or one ConfigurationError naming every problem."""
    entries = _sound_tables(data)
    out: Any = data.get("out", ".")
    errors = _plan_problems(data, out)
    seen: set[str] = set()
    parsed = [_parse_sound(index, entry, seen, errors) for index, entry in enumerate(entries, 1)]
    if errors:
        _refuse(errors)
    return SoundPlan(out, tuple(sound for sound in parsed if sound is not None))


def _sound_tables(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The [[sounds]] tables; a plan without them is refused at once."""
    raw: Any = data.get("sounds")
    if not raw:
        _refuse(["the plan has no sounds; add one or more [[sounds]] tables."])
    if not isinstance(raw, list) or not all(isinstance(s, dict) for s in cast(list[Any], raw)):
        _refuse(["sounds must be a list of tables ([[sounds]])."])
    return cast(list[dict[str, Any]], raw)


def _plan_problems(data: Mapping[str, Any], out: Any) -> list[str]:
    errors: list[str] = [] if isinstance(out, str) else ["out must be a folder path."]
    errors.extend(f"unknown top-level field {key!r}." for key in sorted(data.keys() - _PLAN_FIELDS))
    return errors


def _parse_sound(
    index: int, entry: dict[str, Any], seen: set[str], errors: list[str]
) -> Sound | None:
    """The sound, or None with its problems appended to *errors*."""
    sound_id = _checked_id(index, entry.get("id"), errors)
    if sound_id is None:
        return None
    problems = _identity_problems(sound_id, entry, seen)
    problems.extend(f"{sound_id}: {problem}" for problem in _field_problems(entry))
    errors.extend(problems)
    if problems:
        return None
    raw_start: Any = entry.get("start", 0.0)
    raw_format: Any = entry.get("format")
    return Sound(
        sound_id,
        entry["prompt"],
        float(entry["seconds"]),
        _optional_float(entry.get("influence")),
        entry.get("source", "elevenlabs"),
        start=float(raw_start),
        format=cast(AudioFormat | None, raw_format),
    )


def _checked_id(index: int, sound_id: Any, errors: list[str]) -> str | None:
    if not sound_id:
        errors.append(f"sound {index} needs an id.")
        return None
    if not isinstance(sound_id, str) or not _SAFE_ID.fullmatch(sound_id):
        errors.append(f"{sound_id!r}: the id must be a plain file name (letters, digits, - _ .).")
        return None
    if len(sound_id) > _MAX_ID_LENGTH:
        errors.append(f"sound {index}: the id must be at most {_MAX_ID_LENGTH} characters.")
        return None
    return sound_id


def _identity_problems(sound_id: str, entry: dict[str, Any], seen: set[str]) -> list[str]:
    problems: list[str] = []
    if sound_id.casefold() in seen:  # door.mp3 and Door.mp3 are one file on Windows and macOS
        problems.append(f"{sound_id} is listed twice.")
    seen.add(sound_id.casefold())
    problems.extend(
        f"{sound_id}: unknown field {key!r}." for key in sorted(entry.keys() - _SOUND_FIELDS)
    )
    return problems


def _is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_positive(value: Any) -> bool:
    return _is_number(value) and value > 0


def _is_influence(value: Any) -> bool:
    return value is None or (_is_number(value) and 0 <= value <= 1)


def _is_source(value: Any) -> bool:
    return value in SUPPORTED_SOURCES


def _is_non_negative(value: Any) -> bool:
    return _is_number(value) and math.isfinite(value) and value >= 0


def _is_format(value: Any) -> bool:
    return value is None or value in SUPPORTED_FORMATS


# (field, default, check, message): each [[sounds]] field after the id, in reporting order.
_FIELD_CHECKS: tuple[tuple[str, Any, Callable[[Any], bool], str], ...] = (
    ("prompt", None, _is_text, "prompt must be non-empty text."),
    ("seconds", None, _is_positive, "seconds must be a number above 0."),
    ("influence", None, _is_influence, "influence must be a number from 0 to 1."),
    (
        "source",
        "elevenlabs",
        _is_source,
        "source {value!r} is not supported; use one of {sources}.",
    ),
    ("start", 0.0, _is_non_negative, "start must be a finite number of 0 or more."),
    (
        "format",
        None,
        _is_format,
        "format {value!r} is not supported; use one of {formats}.",
    ),
)


def _field_problems(entry: dict[str, Any]) -> Iterator[str]:
    for name, default, check, message in _FIELD_CHECKS:
        value: Any = entry.get(name, default)
        if not check(value):
            yield message.format(value=value, sources=SUPPORTED_SOURCES, formats=SUPPORTED_FORMATS)


def _optional_float(value: Any) -> float | None:
    return None if value is None else float(value)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _refuse(errors: list[str]) -> NoReturn:
    raise ConfigurationError(
        "Sound plan: " + " ".join(errors),
        charged="no",
        remediation_hint=(
            "Fix the plan file: each [[sounds]] table needs id, prompt and seconds, "
            "with optional influence (0 to 1) and source."
        ),
    )
