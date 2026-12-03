"""Read, validate and change gflow's settings in the dotenv files it loads (#1726).

Reads every source itself and never calls ``get_settings()``: the cached settings would hide
a value just written, and an invalid value in a file must not stop the repair of that file.
Returns data and raises; the inbound adapters own the output.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from gflow_cli import dotenv_file, profile_store, telemetry
from gflow_cli.config import Settings, _resolve_home  # pyright: ignore[reportPrivateUsage]
from gflow_cli.services.config_keys import (
    REGISTRY,
    KeySpec,
    is_gflow_key,
    lookup,
    spellings,
    suggest,
)

Origin = Literal["env", "./.env", "<home>/.env", "config.toml", "telemetry", "default"]
Source = Mapping[str, str | None]

_DOTS = "•" * 4
_PROFILE_NOTE = "no effect: profile resolution reads the environment and config.toml"
_FILE_ONLY_NOTE = "no effect from a file: environment-only"
_HOME_KEY = "GFLOW_CLI_HOME"
_HOME_NOTE = "no effect from <home>/.env: the home is resolved before that file is read"


@dataclass(frozen=True)
class Entry:
    key: str
    value: str | None
    origin: Origin
    path: str | None
    sensitive: bool
    note: str | None = None


class ConfigUsageError(Exception):
    """A request the command refuses as a usage error (exit 2)."""


@dataclass(frozen=True)
class _Sources:
    env: Source
    local: Source
    home: Source
    local_path: Path
    home_path: Path

    def files(self) -> tuple[tuple[Origin, Path, Source], ...]:
        """The dotenv files in precedence order."""
        return (("./.env", self.local_path, self.local), ("<home>/.env", self.home_path, self.home))

    def ordered(self) -> tuple[tuple[Origin, Path | None, Source], ...]:
        return (("env", None, self.env), *self.files())


def env_paths() -> tuple[Path, Path]:
    """``(<home>/.env, ./.env)`` as absolute paths, the files Settings reads."""
    return (_resolve_home() / ".env").absolute(), Path.cwd() / ".env"


def mask(spec: KeySpec, value: str) -> str:
    """Hide a sensitive value; the last 4 characters show only for values of 12 or more."""
    return _DOTS + value[-4:] if spec.mask_tail and len(value) >= 12 else _DOTS


def get(name: str) -> Entry:
    return _entry(_spec(name), _sources())


def entries(*, include_unset: bool) -> list[Entry]:
    """One entry per canonical key; without *include_unset*, only keys given a value."""
    return _entries(_sources(), include_unset=include_unset)


def unknown_keys() -> list[tuple[str, str]]:
    """``(key, absolute path)`` for each gflow-looking key that is not a known key; no values."""
    return _unknown_keys(_sources())


def _entries(src: _Sources, *, include_unset: bool) -> list[Entry]:
    found = [_entry(spec, src) for spec in _canonical_specs()]
    return [e for e in found if include_unset or e.origin != "default"]


def _unknown_keys(src: _Sources) -> list[tuple[str, str]]:
    return [
        (key, str(path))
        for _, path, data in src.files()
        for key in data
        if is_gflow_key(key) and lookup(key) is None
    ]


def validate(spec: KeySpec, raw: str) -> None:
    """Validate *raw* for the key's field alone, through the same validators Settings runs."""
    if spec.field is None:
        return
    try:
        Settings.__pydantic_validator__.validate_assignment(
            Settings.model_construct(), spec.field, raw
        )
    except ValidationError as exc:
        message = str(exc.errors()[0]["msg"]).removeprefix("Value error, ")
        # A validator may echo the value plainly or as its repr (backslashes doubled).
        if spec.sensitive and (raw in message or repr(raw)[1:-1] in message):
            message = "invalid value"
        raise ConfigUsageError(message) from None


def check_settable(name: str, *, local: bool) -> KeySpec:
    """Refuse a key that ``set`` cannot write, so no value is asked for it first."""
    spec = _writable_spec(name)
    key = name.upper()
    if spec.deprecated_by is not None:
        raise ConfigUsageError(f"{key} is deprecated: set {spec.deprecated_by} instead")
    if spec.name == _HOME_KEY and not local:
        raise ConfigUsageError(
            f"{key} locates <home>/.env, so that file cannot set it: write it to ./.env "
            "with --local, or set it in the environment"
        )
    return spec


def set_value(name: str, raw: str, *, local: bool) -> list[str]:
    """Write *raw* for *name* to ``./.env`` (*local*) or ``<home>/.env``; return warnings."""
    spec = check_settable(name, local=local)
    key = name.upper()
    try:
        validate(spec, raw)
    except ConfigUsageError as exc:
        raise ConfigUsageError(f"invalid value for {key}: {exc}") from None
    src = _sources()
    target = src.local_path if local else src.home_path
    try:
        dotenv_file.write(target, spellings(spec), key, raw)
    except ValueError as exc:
        # dotenv_file's messages name the problem, never the value.
        raise ConfigUsageError(f"invalid value for {key}: {exc}") from None
    return _shadows(spec, target, removed=False)


def unset_value(name: str, *, local: bool) -> list[str]:
    """Remove every spelling of *name* from the chosen file; return the sources still setting it."""
    spec = _writable_spec(name, removing=True)
    src = _sources()
    target = src.local_path if local else src.home_path
    dotenv_file.write(target, spellings(spec), name.upper(), None)
    return _shadows(spec, target, removed=True)


def as_json(*, show_origin: bool, include_unset: bool) -> dict[str, object]:
    # One read of the files, so paths, settings and unknown keys describe the same contents.
    src = _sources()
    settings: list[dict[str, object]] = []
    for e in _entries(src, include_unset=include_unset):
        row: dict[str, object] = {"key": e.key, "value": e.value, "sensitive": e.sensitive}
        if show_origin:
            row.update(origin=e.origin, path=e.path, note=e.note)
        settings.append(row)
    return {
        "schema": 1,
        "paths": {"home": str(src.home_path), "local": str(src.local_path)},
        "settings": settings,
        "unknown": [{"key": key, "path": path} for key, path in _unknown_keys(src)],
    }


# --- resolution ---------------------------------------------------------------------------


def _sources() -> _Sources:
    local_path = Path.cwd() / ".env"
    # Read ./.env first: it reports an unreadable file as exit 11 before _resolve_home reads it.
    local = dotenv_file.read(local_path)
    home_path, _ = env_paths()
    # When the working directory is the home, one file is read once.
    same = home_path.resolve() == local_path.resolve()
    home = {} if same else dotenv_file.read(home_path)
    return _Sources(os.environ, local, home, local_path, home_path)


def _canonical_specs() -> list[KeySpec]:
    return list(dict.fromkeys(REGISTRY.values()))


def _spec(name: str) -> KeySpec:
    spec = lookup(name)
    if spec is None:
        hint = suggest(name)
        tail = f"; did you mean {hint}?" if hint else ""
        raise ConfigUsageError(f"unknown key {name.upper()}{tail}")
    return spec


def _writable_spec(name: str, *, removing: bool = False) -> KeySpec:
    spec = _spec(name)
    if spec.delegation == "profile":
        raise ConfigUsageError(f"{spec.name} is stored by `gflow auth use`, not in a .env file")
    if spec.delegation == "telemetry":
        raise ConfigUsageError(f"{spec.name} is stored by `gflow telemetry on|off`")
    if not spec.file_effective and not removing:
        raise ConfigUsageError(
            f"{name.upper()} has no effect from a .env file: set it in the environment instead"
        )
    return spec


def _matches(data: Source, spelling: str) -> list[tuple[str, str]]:
    upper = spelling.upper()
    return [(k, v) for k, v in data.items() if k.upper() == upper and v is not None]


def _match(data: Source, spelling: str) -> tuple[str, str] | None:
    """The last case variant in *data*, the one Settings keeps."""
    hits = _matches(data, spelling)
    return hits[-1] if hits else None


def _match_any(data: Source, names: tuple[str, ...]) -> tuple[str, str] | None:
    for spelling in names:
        hit = _match(data, spelling)
        if hit is not None:
            return hit
    return None


def _resolve(spec: KeySpec, src: _Sources) -> tuple[Origin, Path | None, str, str] | None:
    """The winning ``(origin, path, key, value)``, in the order Settings applies.

    Settings merges both dotenv files before it tries the field's spellings in AliasChoices
    order, so an earlier spelling in ``<home>/.env`` beats a later one in ``./.env``.
    """
    names = spellings(spec)
    hit = _match_any(src.env, names)
    if hit is not None:
        return "env", None, *hit
    for spelling in names:
        for origin, path, data in _effective_files(spec, src):
            hit = _match(data, spelling)
            if hit is not None:
                return origin, path, *hit
    return None


def _effective_files(spec: KeySpec, src: _Sources) -> tuple[tuple[Origin, Path, Source], ...]:
    """The files Settings or ``config._resolve_home`` reads the key from."""
    if not spec.file_effective:
        return ()
    if spec.name == _HOME_KEY:
        return src.files()[:1]
    return src.files()


def _in_a_file(spec: KeySpec, src: _Sources) -> bool:
    return any(_match_any(data, spellings(spec)) for _, _, data in src.files())


def _entry(spec: KeySpec, src: _Sources) -> Entry:
    if spec.delegation == "profile":
        return _profile_entry(spec, src)
    if spec.delegation == "telemetry":
        return _telemetry_entry(spec, src)
    note = None
    if not spec.file_effective and _in_a_file(spec, src):
        note = _FILE_ONLY_NOTE
    elif spec.name == _HOME_KEY and _match(src.home, spec.name) is not None:
        note = _HOME_NOTE
    hit = _resolve(spec, src)
    if hit is None:
        return _shown(spec, spec.name, _default(spec), "default", None, note)
    origin, path, key, value = hit
    return _shown(spec, key, value, origin, path, note)


def _shown(
    spec: KeySpec,
    key: str,
    value: str | None,
    origin: Origin,
    path: Path | None,
    note: str | None = None,
) -> Entry:
    display = mask(spec, value) if spec.sensitive and value is not None else value
    where = None if path is None else str(path)
    return Entry(key, display, origin, where, spec.sensitive, note)


def _default(spec: KeySpec) -> str | None:
    if spec.field is None:
        return None
    value = Settings.model_fields[spec.field].get_default(call_default_factory=True)
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _profile_entry(spec: KeySpec, src: _Sources) -> Entry:
    note = _PROFILE_NOTE if _in_a_file(spec, src) else None
    hit = _match(src.env, spec.name)
    if hit is not None and hit[1]:  # empty is unset, as in profile_store.resolve_profile
        return _shown(spec, hit[0], hit[1], "env", None, note)
    try:
        explicit = profile_store._read_default_profile_name()  # pyright: ignore[reportPrivateUsage]
        # Without an explicit default, the name, if any, is the only profile, picked automatically.
        name = explicit or profile_store.get_default_profile()
        config = profile_store.config_path()
    except ValidationError:
        # The profile store reads Settings, which an invalid file value stops.
        return _shown(spec, spec.name, None, "default", None, note)
    if explicit is None:
        return _shown(spec, spec.name, name, "default", None, note)
    return _shown(spec, spec.name, name, "config.toml", config, note)


def _telemetry_off(name: str, value: str) -> bool:
    """The rule of ``telemetry.killed``: any source can only switch telemetry off."""
    text = value.strip().lower()
    if name == "DO_NOT_TRACK":
        return text not in ("", "0", "false")
    return text not in ("1", "true", "on", "")


def _telemetry_entry(spec: KeySpec, src: _Sources) -> Entry:
    for switch in (spec.name, "DO_NOT_TRACK"):
        for origin, path, data in src.ordered():
            if any(_telemetry_off(switch, value) for _, value in _matches(data, switch)):
                note = "switched off by DO_NOT_TRACK" if switch == "DO_NOT_TRACK" else None
                return _shown(spec, spec.name, "off", origin, path, note)
    if telemetry.opted_out():
        state = src.home_path.parent / telemetry.OFF_FILE
        return _shown(spec, spec.name, "off", "telemetry", state)
    return _shown(spec, spec.name, "on", "default", None)


def _shadows(spec: KeySpec, target: Path, *, removed: bool) -> list[str]:
    """The source that sets the key after the write of *target*, when it is not *target*."""
    hit = _resolve(spec, _sources())
    if hit is None:
        return []
    origin, path, key, _ = hit
    if path is not None and path.resolve() == target.resolve():
        return []
    if origin == "env":
        return [f"{key} is set in the environment, which takes precedence over {target}"]
    verb = "still sets" if removed else "takes precedence and sets"
    return [f"{path} {verb} {key}"]
