"""Profile inventory + default-profile persistence.

Single source of truth for: which Google sessions exist, which one to use
when no `--profile` flag is given, and how to set/clear that default.

Storage layout under $GFLOW_CLI_HOME (default: see gflow_cli.auth.default_profile_root):
    ./profile_<name>/        ← Chromium persistent context per profile
    ./config.toml            ← `default_profile = "<name>"`

Resolution precedence (highest first):
    1. Explicit CLI --profile flag
    2. GFLOW_CLI_PROFILE env var
    3. config.toml's default_profile
    4. Auto-select if exactly one profile exists
    5. Raise NoDefaultProfileError with the list of available profiles
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final, cast

from gflow_cli.auth import default_profile_root, profile_dir, status

if TYPE_CHECKING:
    from pathlib import Path

    from gflow_cli.errors import GFlowError

CONFIG_FILENAME = "config.toml"
PROFILE_DIR_PREFIX = "profile_"
ACCOUNT_FILE = ".gflow_account"
ACCOUNT_MISMATCH_FILE = ".gflow_account_mismatch"
LOCALE_FILE = ".gflow_locale"
OBSERVED_HOST_FILE = ".gflow_observed_host"
OBSERVED_HOSTS: Final[frozenset[str]] = frozenset({"flow.google.com", "labs.google"})

# The probe cannot tell "Flow does not redirect this account" from "the settle
# timed out this once" — `await_url_settled` returns None for both. Committing
# straight to NOT_REDIRECTED on the first no-redirect observation therefore lets a
# single slow network permanently disable the settle, silently restoring #580's
# post-goto race. So a no-redirect observation is PROVISIONAL until a second run
# agrees; the poisoned state cannot arise, and the cost of a false timeout is one
# extra probe rather than a permanent defect.
PROVISIONAL: Final = "?"
NOT_REDIRECTED: Final = ""

# A locale SEGMENT as Flow serves it under /fx/{segment}/tools/flow — bare
# lowercase ISO-639, never a full BCP-47 tag. Enforced on READ because this value
# is interpolated into a URL path: a hand-edited or corrupted file must degrade
# to "probe again", not build https://labs.google/fx/../../etc/passwd/tools/flow.
_LOCALE_SEGMENT_RE = re.compile(r"^[a-z]{2,3}$")

# Mirrors gflow_cli.paths._SAFE_ID_RE — alphanumerics, hyphens, underscores, ≤128 chars.
_SAFE_PROFILE_NAME_RE = re.compile(r"^[\w\-]{1,128}$")


@dataclass(frozen=True)
class ObservedHost:
    """Last Flow host observed serving a profile, with its UTC timestamp (#1212)."""

    host: str
    observed_at: datetime


@dataclass(frozen=True)
class ProfileMeta:
    """Snapshot of one profile on disk."""

    name: str
    profile_dir: Path
    cookies_present: bool
    last_used_at: datetime | None
    is_default: bool
    google_account: str | None = None


class NoDefaultProfileError(RuntimeError):
    """Raised when profile resolution can't pick exactly one profile."""

    def __init__(self, available: list[str]):
        self.available = available
        msg = (
            "Cannot pick a default profile.\n"
            f"Available: {', '.join(available) if available else '(none)'}\n"
            "Run `gflow auth use <name>`, set GFLOW_CLI_PROFILE, or pass --profile."
        )
        super().__init__(msg)


class NoProfilesError(RuntimeError):
    """Raised when no profiles exist at all (caller should trigger login)."""


def config_path(root: Path | None = None) -> Path:
    """Path to the user-level config.toml (under *root*, default $GFLOW_CLI_HOME)."""
    return (root or default_profile_root()) / CONFIG_FILENAME


def _profile_names(root: Path) -> list[str]:
    """Names of the `profile_*` directories under *root*, sorted."""
    if not root.is_dir():
        return []
    return [
        entry.name[len(PROFILE_DIR_PREFIX) :]
        for entry in sorted(root.iterdir())
        if entry.is_dir() and entry.name.startswith(PROFILE_DIR_PREFIX)
    ]


def list_profiles() -> list[ProfileMeta]:
    """Discover every `profile_*` directory under $GFLOW_CLI_HOME.

    Returns them sorted by name. Each entry includes whether it has a Chromium
    cookies file (a coarse "has session" probe — actual validity is only known
    by hitting the live API).
    """
    root = default_profile_root()
    default_name = _read_default_profile_name()
    out: list[ProfileMeta] = []
    for name in _profile_names(root):
        entry = root / f"{PROFILE_DIR_PREFIX}{name}"
        s = status(name)
        last_used = _last_modified(entry)
        google_account = read_account_file(entry)
        out.append(
            ProfileMeta(
                name=name,
                profile_dir=entry,
                cookies_present=bool(s["cookies_present"]),
                last_used_at=last_used,
                is_default=(name == default_name),
                google_account=google_account,
            ),
        )
    return out


def has_any_profiles() -> bool:
    return len(list_profiles()) > 0


def get_default_profile(root: Path | None = None) -> str | None:
    """Resolved default profile name under *root* (default $GFLOW_CLI_HOME), or None.

    Order:
      1. config.toml `default_profile`
      2. Auto: if exactly one profile exists, that one is the de-facto default.
      3. None.
    """
    explicit = _read_default_profile_name(root)
    if explicit:
        return explicit
    names = _profile_names(root or default_profile_root())
    return names[0] if len(names) == 1 else None


def set_default_profile(name: str) -> Path:
    """Persist `name` as the default profile in config.toml. Returns config path.

    Validates the profile dir exists; raises FileNotFoundError otherwise so
    typos don't silently set an unusable default.
    """
    pdir = profile_dir(name)
    if not pdir.exists():
        msg = f"Profile dir not found: {pdir}\nRun `gflow auth login --profile {name}` first."
        raise FileNotFoundError(
            msg,
        )
    cfg = config_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    # Single-key file — keep it minimal so future keys can be added cleanly.
    existing = _load_config()
    existing["default_profile"] = name
    cfg.write_text(_dump_config(existing), encoding="utf-8")
    return cfg


def clear_default_profile() -> None:
    """Remove the default_profile key. Other config keys (future) preserved."""
    cfg = config_path()
    if not cfg.exists():
        return
    existing = _load_config()
    existing.pop("default_profile", None)
    if existing:
        cfg.write_text(_dump_config(existing), encoding="utf-8")
    else:
        cfg.unlink()


def rename_profile(old_name: str, new_name: str) -> Path:
    """Rename a profile directory. Returns the new profile dir path.

    Updates config.toml when old_name was the default. Raises FileNotFoundError
    if old_name doesn't exist; raises FileExistsError if new_name already exists.
    Raises ValueError if new_name contains path-traversal characters.
    """
    if not _SAFE_PROFILE_NAME_RE.match(new_name):
        msg = (
            f"Profile name {new_name!r} contains invalid characters. "
            "Use only letters, digits, hyphens, and underscores (max 128 chars)."
        )
        raise ValueError(
            msg,
        )
    old_dir = profile_dir(old_name)
    new_dir = profile_dir(new_name)
    if not old_dir.exists():
        msg = f"Profile dir not found: {old_dir}"
        raise FileNotFoundError(msg)
    if new_dir.exists():
        msg = (
            f"Profile '{new_name}' already exists: {new_dir}. "
            "Choose a different name or delete it first."
        )
        raise FileExistsError(
            msg,
        )
    old_dir.rename(new_dir)
    if _read_default_profile_name() == old_name:
        existing = _load_config()
        existing["default_profile"] = new_name
        config_path().write_text(_dump_config(existing), encoding="utf-8")
    return new_dir


def delete_profile(name: str) -> Path:
    """Hard-delete the profile dir. Clears it as default if it was set."""
    pdir = profile_dir(name)
    if not pdir.exists():
        msg = f"Profile dir not found: {pdir}"
        raise FileNotFoundError(msg)
    shutil.rmtree(pdir, ignore_errors=False)
    if _read_default_profile_name() == name:
        clear_default_profile()
    return pdir


def resolve_profile(cli_flag: str | None) -> str:
    """Apply the full precedence chain. Raises if no profile can be picked."""
    if cli_flag:
        return cli_flag
    env = os.environ.get("GFLOW_CLI_PROFILE")
    if env:
        return env
    default = get_default_profile()
    if default:
        return default
    profiles = list_profiles()
    if not profiles:
        from gflow_cli.config import active_cdp_url

        if active_cdp_url() is not None:
            return "cdp"
        msg = "No profiles found. Run `gflow auth login` to create one."
        raise NoProfilesError(msg)
    raise NoDefaultProfileError([p.name for p in profiles])


# --- internals --------------------------------------------------------------


def _read_default_profile_name(root: Path | None = None) -> str | None:
    cfg = _load_config(root)
    val = cfg.get("default_profile")
    return val if isinstance(val, str) and val else None


def _load_config(root: Path | None = None) -> dict[str, object]:
    cfg = config_path(root)
    if not cfg.exists():
        return {}
    try:
        with cfg.open("rb") as f:
            return dict(tomllib.load(f))
    except (tomllib.TOMLDecodeError, OSError):
        return {}


def _dump_config(data: dict[str, object]) -> str:
    """Tiny TOML serialiser — only handles flat string keys (sufficient for now).

    Avoids adding `tomli-w` as a dependency. Switch to it if config grows
    nested tables or non-string values.
    """
    lines: list[str] = []
    for key, value in sorted(data.items()):
        if not isinstance(value, str):
            msg = (
                f"Only string values are supported in config.toml; "
                f"got {type(value).__name__} for key {key!r}."
            )
            raise TypeError(
                msg,
            )
        # Escape backslashes and double-quotes in TOML basic string.
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{key} = "{escaped}"')
    return "\n".join(lines) + "\n"


def read_account_locale(profile_path: Path) -> str | None:
    """Cached account-locale probe outcome for a profile dir (#587). FOUR states.

    ``None``               — never probed; probe, then record the outcome.
    :data:`PROVISIONAL`    — ONE no-redirect observation; probe again to confirm.
    :data:`NOT_REDIRECTED` — two agreed; skip the settle, there is nothing to wait for.
    ``"pt"``               — the account's locale segment.

    Anything else reads as ``None`` so a corrupt file self-heals: the value is
    interpolated into a URL path, and ``ValueError`` covers the undecodable-bytes
    case that would otherwise crash every listing command.
    """
    try:
        raw = (profile_path / LOCALE_FILE).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    if not raw:
        return NOT_REDIRECTED
    if raw == PROVISIONAL:
        return PROVISIONAL
    return raw if _LOCALE_SEGMENT_RE.match(raw) else None


def write_account_locale(profile_path: Path, value: str | None) -> None:
    """Persist a probe outcome verbatim; ``None`` means :data:`NOT_REDIRECTED`.

    Best-effort: a failed cache write costs one extra probe, never a run.
    """
    try:
        (profile_path / LOCALE_FILE).write_text(value or NOT_REDIRECTED, encoding="utf-8")
    except OSError:
        return


def next_locale_state(cached: str | None, observed: str | None) -> str:
    """Fold a fresh probe outcome into the cached one (#587).

    A no-redirect observation only reaches :data:`NOT_REDIRECTED` by agreeing with
    a previous one, which is what makes a single transient settle timeout cost an
    extra probe instead of permanently disabling the settle. A segment is always
    taken at face value — Flow stating a locale is not ambiguous the way silence is.
    """
    if observed is not None:
        return observed
    # Silence corroborates an earlier silence; it never demotes a committed state.
    # Since #639 the ``NOT_REDIRECTED`` case is REACHABLE from the client: it now
    # skips only the settle and still reads ``<html lang>``, so a latched profile
    # folds a fresh observation through here on every run. That is the point — the
    # state was absorbing precisely because this was unreachable.
    return NOT_REDIRECTED if cached in (PROVISIONAL, NOT_REDIRECTED) else PROVISIONAL


def account_locale_for(profile_name: str) -> str | None:
    """Cached locale SEGMENT for a named profile, or ``None`` when unknown (#587).

    The offline entry point: catalog listings know a profile name, not a dir, and
    have no browser to ask. Only a real segment is a locale — the bookkeeping
    states must never leak into a URL, and :data:`PROVISIONAL` is truthy, so this
    checks the shape rather than truthiness. A catalog row can outlive its profile
    dir, so a missing dir is a normal ``None``.
    """
    cached = read_account_locale(profile_dir(profile_name))
    if cached is None or not _LOCALE_SEGMENT_RE.match(cached):
        return None
    return cached


def is_valid_profile_name(name: str) -> bool:
    """True when ``name`` is a plain profile identifier with no path traversal characters."""
    return bool(_SAFE_PROFILE_NAME_RE.match(name))


def read_observed_host(profile_path: Path) -> ObservedHost | None:
    """Read the last Flow host observed serving ``profile_path``, or ``None`` (#1212).

    Corrupt, truncated, unknown-host or naive-timestamp files degrade to ``None``
    so an offline read never crashes or claims an unrecognised host.
    """
    try:
        raw = (profile_path / OBSERVED_HOST_FILE).read_text(encoding="utf-8")
        data: object = json.loads(raw)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    mapping = cast("dict[str, object]", data)
    host = mapping.get("host")
    raw_ts = mapping.get("observed_at")
    if not isinstance(host, str) or host not in OBSERVED_HOSTS or not isinstance(raw_ts, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw_ts)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return ObservedHost(host=host, observed_at=parsed.astimezone(UTC))


def write_observed_host(
    profile_path: Path,
    host: str,
    *,
    observed_at: datetime | None = None,
) -> None:
    """Persist the last Flow host observed serving ``profile_path`` (#1212).

    Best-effort and atomic: never raises on I/O failure or an uncreated profile dir,
    and never records anything outside :data:`OBSERVED_HOSTS`.
    """
    if host not in OBSERVED_HOSTS or not profile_path.is_dir():
        return
    ts = (observed_at or datetime.now(UTC)).astimezone(UTC)
    payload = json.dumps(
        {
            "host": host,
            "observed_at": ts.isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
    )
    target = profile_path / OBSERVED_HOST_FILE
    tmp = profile_path / f"{OBSERVED_HOST_FILE}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        tmp.write_text(payload + "\n", encoding="utf-8")
        tmp.replace(target)
    except OSError:
        tmp.unlink(missing_ok=True)


def observed_host_for(profile_name: str) -> ObservedHost | None:
    """Last observed Flow host for a named profile, or ``None`` if unobserved/invalid (#1212)."""
    if not is_valid_profile_name(profile_name):
        return None
    return read_observed_host(profile_dir(profile_name))


def read_account_file(profile_path: Path) -> str | None:
    """Read the Google account email from the profile's .gflow_account file.

    The file is untrusted input — a truncated write, a hand edit, a Google
    display string. Its value is interpolated into a CSS attribute selector
    (``[data-email="{email}" i]``), where a double quote closes the attribute
    early and makes ``locator.count()`` raise a raw Playwright parse error that
    escapes every typed handler as a generic exit 1. Guarding here rather than
    at the call site fixes every caller at once: the chooser raises its own
    "nothing recorded" error, and ``list_profiles`` keeps working on a profile
    whose file is damaged (it decodes as UTF-8, so a non-UTF-8 file otherwise
    breaks ``gflow auth list`` for every profile, not just the damaged one).
    """
    account_file = profile_path / ACCOUNT_FILE
    try:
        raw = account_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not raw or "@" not in raw or '"' in raw or any(c.isspace() for c in raw):
        return None
    return raw


def mark_account_mismatch(profile_path: Path, required: str) -> None:
    """Record that ``gflow auth login --account REQUIRED`` signed in as someone else (#773)."""
    (profile_path / ACCOUNT_MISMATCH_FILE).write_text(f"{required.strip()}\n", encoding="utf-8")


def clear_account_mismatch(profile_path: Path) -> None:
    (profile_path / ACCOUNT_MISMATCH_FILE).unlink(missing_ok=True)


def read_account_mismatch(profile_path: Path) -> str | None:
    """The account the marked profile must be signed in as, or ``None`` when unmarked."""
    marker = profile_path / ACCOUNT_MISMATCH_FILE
    if not marker.is_file():
        return None
    try:
        return marker.read_text(encoding="utf-8").strip() or "<email>"
    except (OSError, UnicodeDecodeError):
        return "<email>"


def account_mismatch_error(profile_path: Path, required: str) -> GFlowError:
    from gflow_cli.errors import FlowAccountChooserError

    name = profile_path.name.removeprefix(PROFILE_DIR_PREFIX)
    return FlowAccountChooserError(
        detail=(
            f"Profile '{name}' is signed in as a different Google account than the last "
            f"`gflow auth login --account {required}` required, so it was not used."
        ),
        remediation_hint=(
            f"Sign in as {required}: run `gflow auth login --profile {name} --account "
            f"{required}`. A login that signs in as {required} clears this refusal."
        ),
    )


def refuse_if_account_mismatch(profile_path: Path) -> None:
    """Raise exit 38 while the profile carries the mismatch marker: it holds the wrong account."""
    if (required := read_account_mismatch(profile_path)) is not None:
        raise account_mismatch_error(profile_path, required)


def _last_modified(path: Path) -> datetime | None:
    try:
        # Best-effort: latest mtime among the cookies file or the dir itself.
        candidates = [path]
        for sub in (path / "Default" / "Cookies", path / "Cookies"):
            if sub.exists():
                candidates.append(sub)
        ts = max(p.stat().st_mtime for p in candidates)
        return datetime.fromtimestamp(ts, tz=UTC)
    except OSError:
        return None
