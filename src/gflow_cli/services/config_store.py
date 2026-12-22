"""Read, validate and change gflow's settings in the dotenv files it loads (#1726).

Reads every source itself and never calls ``get_settings()``: the cached settings would hide
a value just written, and an invalid value in a file must not stop the repair of that file.
Returns data and raises; the inbound adapters own the output.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, ValidationError

from gflow_cli import config as _config
from gflow_cli import dotenv_file, paths, profile_store, telemetry
from gflow_cli.config import (
    Settings,
    _resolve_home,  # pyright: ignore[reportPrivateUsage]
    _truthy,  # pyright: ignore[reportPrivateUsage]
    resolve_browser_visibility_alias,
)
from gflow_cli.errors import GFlowError
from gflow_cli.services.config_keys import (
    REGISTRY,
    KeySpec,
    is_gflow_key,
    lookup,
    spellings,
    suggest,
)

Origin = Literal["env", "./.env", "env-file", "<home>/.env", "config.toml", "telemetry", "default"]
Source = Mapping[str, str | None]

_DOTS = "•" * 4
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
_PROFILE_NOTE = "no effect: profile resolution reads the environment and config.toml"
_FILE_ONLY_NOTE = "no effect from a file: environment-only"
_HOME_KEY = "GFLOW_CLI_HOME"
_HOME_NOTE = "no effect from <home>/.env: the home is resolved before that file is read"
#: What a key resolves to when nothing sets it and its Settings default is None.
# Defaults gflow applies outside Settings, also behind an empty value (they read `or`).
_APPLIED_DEFAULTS = {
    "GFLOW_CLI_UI_MODE": "auto",  # config.resolve_ui_mode
    "GFLOW_CLI_TRANSPORT": "direct_http",  # api.transports._DEFAULT_TRANSPORT
    "GFLOW_CLI_JITTER_RANGE": "0.5-1.5",  # catalog_sync._DEFAULT_JITTER_RANGE
}
_DB_KEY = "GFLOW_CLI_DB_PATH"  # Settings.resolved_db_path: <home>/gflow.db


@dataclass(frozen=True)
class _Drive:
    """A deprecated key that sets a canonical key when the canonical key itself is unset."""

    alias: str
    when_true: str
    when_false: str | None  # None: a false value drives nothing


#: In the order Settings and config.resolve_ui_mode apply them.
_DRIVERS: dict[str, tuple[_Drive, ...]] = {
    "GFLOW_CLI_BROWSER_VISIBILITY": (_Drive("GFLOW_CLI_HEADLESS", "headless", "auto"),),
    "GFLOW_CLI_UI_MODE": (
        _Drive("GFLOW_CLI_PREFER_CLASSIC", "classic", None),
        _Drive("GFLOW_CLI_FORCE_AGENT_UI", "agentic", None),
    ),
}


@dataclass(frozen=True)
class Entry:
    """One key as gflow sees it: what is stored (*value*) and what applies (*effective*).

    Both are masked for a sensitive key. *via* names the deprecated key that sets it.
    """

    key: str
    value: str | None
    origin: Origin
    path: str | None
    sensitive: bool
    note: str | None = None
    effective: str | None = None
    via: str | None = None

    @property
    def state(self) -> Literal["set", "unset"]:
        return "unset" if self.origin == "default" else "set"


class ConfigUsageError(Exception):
    """A request the command refuses as a usage error (exit 2)."""


@dataclass(frozen=True)
class _Sources:
    env: Source
    local: Source
    home: Source
    local_path: Path
    home_path: Path
    local_origin: Origin = "./.env"

    def files(self) -> tuple[tuple[Origin, Path, Source], ...]:
        """The dotenv files in precedence order."""
        return (
            (self.local_origin, self.local_path, self.local),
            ("<home>/.env", self.home_path, self.home),
        )

    def ordered(self) -> tuple[tuple[Origin, Path | None, Source], ...]:
        return (("env", None, self.env), *self.files())


def local_env_path() -> Path:
    """Active ``--env-file`` / ``GFLOW_CLI_ENV_FILE`` path, else ``./.env``."""
    explicit = _config.explicit_env_file()
    if explicit is not None:
        return explicit.absolute()
    return Path.cwd() / ".env"


_WIN_SAFE_ARG = re.compile(r"[A-Za-z0-9_./:\\-]+")


def quote_arg(value: str) -> str:
    """Quote a path for repair commands across POSIX and Windows shells."""
    if sys.platform != "win32":
        return shlex.quote(value)
    if _WIN_SAFE_ARG.fullmatch(value):
        return value
    if "$" not in value and "`" not in value and '"' not in value:
        return f'"{value}"'
    return subprocess.list2cmdline([value])


def env_file_flag() -> str:
    """`` --env-file PATH`` for a repair command, so it acts on the file this run read."""
    explicit = _config.explicit_env_file()
    return "" if explicit is None else f" --env-file {quote_arg(str(explicit.absolute()))}"


def env_paths() -> tuple[Path, Path]:
    """``(<home>/.env, <named env file or ./.env>)`` as absolute paths."""
    explicit = _config.explicit_env_file()
    if explicit is not None:
        _config.validate_explicit_env_file(explicit)
    return (_resolve_home() / ".env").absolute(), local_env_path()


def mask(spec: KeySpec, value: str) -> str:
    """Hide a sensitive value; the last 4 characters show only for values of 12 or more."""
    return _DOTS + value[-4:] if spec.mask_tail and len(value) >= 12 else _DOTS


def get(name: str) -> Entry:
    return _entry(_spec(name), _sources())


def canonical_count() -> int:
    """How many keys ``list --all`` shows: one per canonical key."""
    return len(_canonical_specs())


def entries(*, include_unset: bool) -> list[Entry]:
    """One entry per canonical key; without *include_unset*, only keys given a value, plus
    ``GFLOW_CLI_HOME`` when its ``<home>/.env`` line has no effect (#1746)."""
    return _entries(_sources(), include_unset=include_unset)


def unknown_keys() -> list[tuple[str, str]]:
    """``(key, absolute path)`` for each gflow-looking key that is not a known key; no values."""
    return _unknown_keys(_sources())


def ineffective_home_env_path() -> Path | None:
    """``<home>/.env`` when that file sets ``GFLOW_CLI_HOME`` (which has no effect, #1746)."""
    src = _sources()
    return src.home_path if _match(src.home, _HOME_KEY) is not None else None


def _entries(src: _Sources, *, include_unset: bool) -> list[Entry]:
    found = [_entry(spec, src) for spec in _canonical_specs()]
    return [e for e in found if include_unset or e.origin != "default" or e.note == _HOME_NOTE]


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
        raise ConfigUsageError(_reason(spec, raw, str(exc.errors()[0]["msg"]))) from None


def _reason(spec: KeySpec, raw: str | None, message: str) -> str:
    """A validator's message, never repeating a secret (``None``: value unknown).

    Fails closed: a message that still holds the secret after the rewrite becomes generic.
    """
    message = message.removeprefix("Value error, ")
    if spec.sensitive:
        return "invalid value" if raw is None or _echoes(message, raw) else message
    if not spec.url:
        return message
    if raw is None:
        return "invalid value" if "@" in message else message
    hidden = _userinfo(raw)
    if not hidden:
        return message
    for echo in (raw, _escaped(raw)):
        message = message.replace(echo, _hide_userinfo(raw))
    # Fail closed where the user part would leak: right before the '@' it precedes.
    return "invalid value" if _echoes(message, hidden + "@") else message


def _echoes(message: str, text: str) -> bool:
    """A validator may quote *text* plainly or as its repr (backslashes doubled)."""
    return text in message or _escaped(text) in message


def _escaped(text: str) -> str:
    return repr(text)[1:-1]


@dataclass(frozen=True)
class InvalidValue:
    """The value behind a ``ValidationError`` from Settings, as its source holds it.

    *key* is the spelling in the source and *shown* the value, masked for a sensitive key.
    Without *spec* the error named no key; without *origin* no source holds the key.
    """

    reason: str
    spec: KeySpec | None = None
    key: str | None = None
    shown: str | None = None
    origin: Origin | None = None
    path: Path | None = None


def describe_invalid(exc: ValidationError) -> InvalidValue:
    """Name the key, value and source behind *exc* from the files, never from its ``input``.

    pydantic's location only picks the field: it reports the first alias choice, not the
    spelling the source holds.
    """
    errors = exc.errors()
    loc = errors[0]["loc"] if errors else ()
    spec = _spec_for_field(str(loc[0])) if loc else None
    if spec is None:
        reason = "a value in the environment or a .env file is invalid"
        detail = str(errors[0]["msg"]).removeprefix("Value error, ") if errors else ""
        return InvalidValue(f"{reason}: {detail}" if detail else reason)
    message = str(errors[0]["msg"])
    try:
        hit = _resolve(spec, _sources())
    except (GFlowError, OSError, UnicodeDecodeError):  # a file it cannot read: no source to name
        hit = None
    if hit is None:
        return InvalidValue(_reason(spec, None, message), spec)
    origin, path, key, raw = hit
    shown = _safe(spec, raw)
    # Redact the input Settings refused: the file may hold another value by now.
    rejected = errors[0].get("input")
    reason = _reason(spec, rejected if isinstance(rejected, str) else None, message)
    return InvalidValue(reason, spec, key, shown, origin, path)


def _spec_for_field(name: str) -> KeySpec | None:
    return lookup(name) or next((s for s in _canonical_specs() if s.field == name), None)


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


def unset_unknown(name: str, *, local: bool) -> tuple[str, Path]:
    """Remove a ``GFLOW_*`` key gflow does not know from the chosen file: ``(key, path)``.

    Only a key that is in that file goes; anything else is refused before the file is touched.
    """
    src = _sources()
    # Read the target itself: when it is also ./.env, _sources holds it once, as local.
    target, other = (src.local_path, src.home) if local else (src.home_path, src.local)
    present = _unknown_in(dotenv_file.read(target))
    hit = next((key for key in present if key.upper() == name.upper()), None)
    if hit is not None:
        dotenv_file.write(target, (hit,), hit, None)
        return hit, target
    if any(key.upper() == name.upper() for key in _unknown_in(other)):
        fix = "drop --local" if local else "add --local"
        where = "<home>/.env" if local else src.local_origin
        raise ConfigUsageError(f"{name.upper()} is in {where}, not in {target}: {fix}")
    hint = suggest(name, tuple(present))
    tail = f"; did you mean {hint}?" if hint else ""
    raise ConfigUsageError(f"unknown key {name.upper()}{tail}")


def _unknown_in(data: Mapping[str, str | None]) -> list[str]:
    return [key for key in data if is_gflow_key(key) and lookup(key) is None]


def as_json(*, show_origin: bool, include_unset: bool) -> dict[str, object]:
    # One read of the files, so paths, settings and unknown keys describe the same contents.
    src = _sources()
    settings: list[dict[str, object]] = []
    for e in _entries(src, include_unset=include_unset):
        settings.append(row(e, show_origin=show_origin))
    return {
        "schema": 1,
        "paths": {"home": str(src.home_path), "local": str(src.local_path)},
        "settings": settings,
        "unknown": [{"key": key, "path": path} for key, path in _unknown_keys(src)],
    }


def row(e: Entry, *, show_origin: bool) -> dict[str, object]:
    """An entry as JSON; *show_origin* adds where it comes from."""
    out: dict[str, object] = {
        "key": e.key,
        "state": e.state,
        "value": e.value,
        "effective": e.effective,
        "sensitive": e.sensitive,
        "via": e.via,
    }
    if show_origin:
        out.update(origin=e.origin, path=e.path, note=e.note)
    return out


# --- resolution ---------------------------------------------------------------------------


def _sources() -> _Sources:
    explicit = _config.explicit_env_file()
    if explicit is not None:
        _config.validate_explicit_env_file(explicit)
        local_origin: Origin = "env-file"
    else:
        local_origin = "./.env"
    local_path = local_env_path()
    # Read the local/named file first: reports an unreadable file as exit 11 before _resolve_home.
    local = dotenv_file.read(local_path)
    home_path, _ = env_paths()
    # When the working directory is the home, one file is read once.
    same = home_path.resolve() == local_path.resolve()
    home = {} if same else dotenv_file.read(home_path)
    return _Sources(os.environ, local, home, local_path, home_path, local_origin)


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
        key, value = hit
        legacy = _config.PROMOTED_LEGACY.get(
            key
        )  # promoted at import; named while it still holds it
        named = legacy if legacy is not None and src.env.get(legacy) == value else key
        return "env", None, named, value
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
        driven = _driven(spec, src)
        if driven is not None:
            return driven[1]
        return _shown(spec, spec.name, None, "default", None, note, effective=_default(spec, src))
    return _stored_entry(spec, src, hit, note)


def _stored_entry(
    spec: KeySpec, src: _Sources, hit: tuple[Origin, Path | None, str, str], note: str | None
) -> Entry:
    """A key some source holds: what applies, and the note that explains it."""
    origin, path, key, value = hit
    effective, refusal = _applied(spec, value)
    if (
        refusal is None
        and not effective
        and (spec.name in _APPLIED_DEFAULTS or spec.name == _DB_KEY)
    ):
        effective = _default(spec, src)
    if refusal is not None:
        note = f"{_safe(spec, value)!r} is invalid, so other commands stop with exit 11: {refusal}"
    elif spec.deprecated_by is not None:
        note = _deprecated_note(spec, src)
    elif value == "" and effective != "" and note is None:
        note = _empty_note(spec, effective, src)
    return _shown(spec, key, value, origin, path, note, effective=effective)


def _driven(spec: KeySpec, src: _Sources) -> tuple[KeySpec, Entry] | None:
    """The canonical key's entry when a deprecated key sets it, with that key's spec.

    A refused deprecated value stops every command, so then nothing applies to the key.
    """
    hits = [
        (drive, alias, hit)
        for drive in _DRIVERS.get(spec.name, ())
        if (hit := _resolve(alias := _spec(drive.alias), src)) is not None
    ]
    for _, alias, (_, _, key, raw) in hits:
        refusal = _applied(alias, raw)[1]
        if refusal is not None:
            note = f"{key}={raw!r} is invalid, so other commands stop with exit 11: {refusal}"
            return alias, _shown(spec, spec.name, None, "default", None, note, effective=None)
    for drive, alias, (origin, path, key, raw) in hits:
        effective = drive.when_true if _truthy(raw) else drive.when_false
        if effective is not None:
            note = f"set by the deprecated {key}={raw}"
            entry = _shown(spec, spec.name, None, origin, path, note, effective=effective, via=key)
            return alias, entry
    return None


def _deprecated_note(spec: KeySpec, src: _Sources) -> str:
    canonical = _spec(spec.deprecated_by or "")
    if _resolve(canonical, src) is not None:
        return f"deprecated; no effect: {canonical.name} is set"
    driven = _driven(canonical, src)
    if driven is not None and driven[0] is spec:
        return f"deprecated; applies as {canonical.name}={driven[1].effective}"
    return "deprecated; no effect"


def _shown(
    spec: KeySpec,
    key: str,
    value: str | None,
    origin: Origin,
    path: Path | None,
    note: str | None = None,
    *,
    effective: str | None,
    via: str | None = None,
) -> Entry:
    where = None if path is None else str(path)
    shown_value, shown_effective = _safe(spec, value), _safe(spec, effective)
    return Entry(key, shown_value, origin, where, spec.sensitive, note, shown_effective, via)


def _safe(spec: KeySpec, text: str | None) -> str | None:
    """*text* as gflow may print it: masked for a secret, a URL's credentials hidden."""
    if not text:
        return text
    if spec.sensitive:
        return mask(spec, text)
    return _hide_userinfo(text) if spec.url else text


def _hide_userinfo(url: str) -> str:
    """*url* with all before its last '@' hidden, the scheme kept: no separator to stop at.

    shortcut: an '@' in the path or query hides the host too; fails closed on a credential.
    """
    start = _scheme_len(url)
    return url[:start] + _DOTS + url[url.rfind("@") :] if _userinfo(url) else url


def _userinfo(url: str) -> str:
    """What precedes the last '@' of *url*, after its scheme; ``""`` without an '@'."""
    return url[_scheme_len(url) : max(url.rfind("@"), 0)]


def _scheme_len(url: str) -> int:
    scheme = _SCHEME.match(url)
    return scheme.end() if scheme else 0


def _applied(spec: KeySpec, raw: str) -> tuple[str | None, str | None]:
    """``(effective, refusal)``: *raw* as the key's own field validators read it.

    One field in isolation, as ``validate`` checks it, so another invalid value cannot stop it.
    ``""`` may read as the default or ``None``. A value the field refuses applies nowhere, since
    every other command stops on it: no effective value, only the refusal. A deprecated key
    stays as written once its field accepts it, after the model's own rewrite: Settings turns
    ``HEADLESS`` into a boolean before the field reads it, and leaves ``FORCE_AGENT_UI`` strict.
    Validating the whole model instead would report an unrelated invalid value.
    """
    if spec.field is None:
        return raw, None
    model = Settings.model_construct()
    try:
        if spec.deprecated_by is not None:
            data = resolve_browser_visibility_alias({spec.field: raw})
            Settings.__pydantic_validator__.validate_assignment(model, spec.field, data[spec.field])
            return raw, None
        Settings.__pydantic_validator__.validate_assignment(model, spec.field, raw)
    except ValidationError as exc:
        return None, _reason(spec, raw, str(exc.errors()[0]["msg"]))
    return _text(getattr(model, spec.field)), None


def _empty_note(spec: KeySpec, effective: str | None, src: _Sources) -> str:
    if effective is None:
        return "empty; no value applies"
    if effective == _default(spec, src):
        return "empty; the default applies"
    shown = mask(spec, effective) if spec.sensitive else effective
    return f"empty; applies as {shown}"


def _default(spec: KeySpec, src: _Sources) -> str | None:
    if spec.name in _APPLIED_DEFAULTS:
        return _APPLIED_DEFAULTS[spec.name]
    if spec.name == _DB_KEY:
        return str(paths.database_path(_settings_home(src)))
    if spec.field is None:
        return None
    return _text(Settings.model_fields[spec.field].get_default(call_default_factory=True))


def _text(value: object) -> str | None:
    """A Settings value as dotenv text."""
    if value is None:
        return None
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def _profile_entry(spec: KeySpec, src: _Sources) -> Entry:
    note = _PROFILE_NOTE if _in_a_file(spec, src) else None
    hit = _match(src.env, spec.name)
    if hit is not None and hit[1]:  # empty is unset, as in profile_store.resolve_profile
        return _shown(spec, hit[0], hit[1], "env", None, note, effective=hit[1])
    # The home Settings applies, from the files: an invalid file value stops Settings.
    root = _settings_home(src)
    explicit = profile_store._read_default_profile_name(root)  # pyright: ignore[reportPrivateUsage]
    # Without an explicit default, the name, if any, is the only profile, picked automatically.
    name = explicit or profile_store.get_default_profile(root)
    config = profile_store.config_path(root)
    if explicit is None:
        return _shown(spec, spec.name, None, "default", None, note, effective=name)
    return _shown(spec, spec.name, name, "config.toml", config, note, effective=name)


def _settings_home(src: _Sources) -> Path:
    """The home Settings uses for profiles, config.toml and the database.

    The first source holding ``GFLOW_CLI_HOME`` wins, even with an empty value, which
    means the default home. ``<home>/.env`` is ignored, matching ``_resolve_home`` (#1746).
    """
    for data in (src.env, src.local):
        hit = _match(data, _HOME_KEY)
        if hit is not None:
            return Path(hit[1]) if hit[1].strip() else paths.default_home()
    return paths.default_home()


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
                return _shown(spec, spec.name, "off", origin, path, note, effective="off")
    if telemetry.opted_out():
        state = src.home_path.parent / telemetry.OFF_FILE
        return _shown(spec, spec.name, "off", "telemetry", state, effective="off")
    return _shown(spec, spec.name, None, "default", None, effective="on")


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
