"""The sound plan and the provenance of a delivered sound, as data (#1797).

Pure domain: no file, network or provider I/O. A provider's own limits (ElevenLabs'
0.5 to 30 s range) live in its adapter, so a source with other limits fits the same plan.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal, NoReturn, cast

from gflow_cli.errors import ConfigurationError

SoundStatus = Literal["made", "kept", "planned", "skipped", "failed"]

SUPPORTED_SOURCES = ("elevenlabs",)

_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_SOUND_FIELDS = frozenset({"id", "prompt", "seconds", "influence", "source"})
_PLAN_FIELDS = frozenset({"out", "sounds"})


@dataclass(frozen=True)
class Sound:
    """One sound to obtain: what to ask for and how long it is."""

    id: str
    prompt: str
    seconds: float
    influence: float | None = None  # how literally the generator follows the prompt, 0 to 1
    source: str = "elevenlabs"

    @property
    def file(self) -> str:
        return f"{self.id}.mp3"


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

    def payload(self) -> dict[str, Any]:
        return asdict(self)


def parse_sound_plan(data: Mapping[str, Any]) -> SoundPlan:
    """The plan from a parsed TOML mapping, or one ConfigurationError naming every problem."""
    raw: Any = data.get("sounds")
    if not raw:
        _refuse(["the plan has no sounds; add one or more [[sounds]] tables."])
    if not isinstance(raw, list) or not all(isinstance(s, dict) for s in cast(list[Any], raw)):
        _refuse(["sounds must be a list of tables ([[sounds]])."])
    entries = cast(list[dict[str, Any]], raw)
    out = data.get("out", ".")
    errors: list[str] = [] if isinstance(out, str) else ["out must be a folder path."]
    errors.extend(f"unknown top-level field {key!r}." for key in sorted(data.keys() - _PLAN_FIELDS))
    seen: set[str] = set()
    sounds: list[Sound] = []
    for index, entry in enumerate(entries, start=1):
        sound = _parse_sound(index, entry, seen, errors)
        if sound is not None:
            sounds.append(sound)
    if errors:
        _refuse(errors)
    return SoundPlan(out, tuple(sounds))


def _parse_sound(
    index: int, entry: dict[str, Any], seen: set[str], errors: list[str]
) -> Sound | None:
    sound_id = entry.get("id")
    if not sound_id:
        errors.append(f"sound {index} needs an id.")
        return None
    if not isinstance(sound_id, str) or not _SAFE_ID.fullmatch(sound_id):
        errors.append(f"{sound_id!r}: the id must be a plain file name (letters, digits, - _ .).")
        return None
    before = len(errors)
    if sound_id.casefold() in seen:  # door.mp3 and Door.mp3 are one file on Windows and macOS
        errors.append(f"{sound_id} is listed twice.")
    seen.add(sound_id.casefold())
    errors.extend(
        f"{sound_id}: unknown field {key!r}." for key in sorted(entry.keys() - _SOUND_FIELDS)
    )
    prompt: Any = entry.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        errors.append(f"{sound_id}: prompt must be non-empty text.")
    seconds: Any = entry.get("seconds")
    if not _is_number(seconds) or seconds <= 0:
        errors.append(f"{sound_id}: seconds must be a number above 0.")
    influence: Any = entry.get("influence")
    if influence is not None and (not _is_number(influence) or not 0 <= influence <= 1):
        errors.append(f"{sound_id}: influence must be a number from 0 to 1.")
    source: Any = entry.get("source", "elevenlabs")
    if source not in SUPPORTED_SOURCES:
        errors.append(
            f"{sound_id}: source {source!r} is not supported; use one of {SUPPORTED_SOURCES}."
        )
    if len(errors) > before:
        return None
    return Sound(
        sound_id,
        prompt,
        float(seconds),
        None if influence is None else float(influence),
        source,
    )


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
