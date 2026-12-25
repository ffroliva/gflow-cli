"""Read-only health checks for ``gflow doctor`` (#542).

Brew-doctor philosophy: diagnose, never heal. Every check inspects local
state (catalog DB, environment, auth files) and reports a :class:`Finding`;
nothing is migrated, repaired, or written. Two checks are not local, and send
nothing while the direct read is disabled or a proxy is configured:
``auth.wire_read`` sends one GET and one POST to flow.google.com for the
default profile (``flow_wire.health``), and ``models.catalog_drift`` one more
POST (``HTrJv``, Flow's model catalog, #1550). The opt-in ``composer.served``
(``--composer PROJECT_ID``, #1386) opens the profile's browser on one project page and
reads which composer rendered, clicking nothing on the project page.
All DB access goes through :meth:`DataStore.open_readonly`, and every check
runs inside a guard that
converts unexpected exceptions into a "fail" finding — doctor must never
crash on a damaged database.

Severity model:

- ``pass`` — check ran, nothing to report.
- ``info`` — worth knowing, not a defect. Info findings do NOT flip
  ``overall_status``; only warn/fail do (``ok`` -> ``issues``).
- ``warn`` — actionable defect; remediation carries a copy-pasteable command.
- ``fail`` — broken state the doctor cannot examine further.

Thresholds: an operation in ``status='started'`` with no ``completed_at``,
or a queue task in ``status='processing'``, counts as *stuck* only once its
start/claim timestamp is older than 24 hours — recency, not status alone.

Redaction: findings identify rows by UUID only (never display-name values),
route filesystem paths through :func:`safe_path_text`, and strip C0/C1
control characters from all composed strings.
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import structlog

# _cli_helpers is imported as a module (not `from ... import safe_path_text`)
# so tests patching gflow_cli._cli_helpers.safe_path_text reach this layer.
from gflow_cli import _cli_helpers, browser_manager, paths, profile_store
from gflow_cli.api import flow_wire, model_catalog
from gflow_cli.data.store import DataStore, inspect_schema
from gflow_cli.errors import (
    ConfigurationError,
    DataStoreError,
    GFlowError,
    NetworkError,
    RateLimitError,
    SecurityError,
)
from gflow_cli.redaction import redact_sensitive_text
from gflow_cli.services import config_store, log_secrets
from gflow_cli.services import model_catalog as model_catalog_svc
from gflow_cli.services.image_ports import GEMINI_PROFILE

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterable

    from gflow_cli.config import Settings

log = structlog.get_logger(__name__)

Severity = Literal["pass", "info", "warn", "fail"]

_WIRE_READ = "auth.wire_read"
_MODEL_CATALOG = "models.catalog_drift"
_BROWSER_BINARY = "env.browser_binary"
_UNKNOWN_KEYS = "env.unknown_keys"
_LOG_SECRETS = "env.saved_logs"

#: Frozen v1 check inventory — mirrored by tests/fixtures/doctor_env.py.
CHECK_IDS: tuple[str, ...] = (
    "catalog.display_name_missing",
    "catalog.local_file_missing",
    "catalog.sha256_null",
    "db.migration_drift",
    "db.wal_state",
    "operations.stuck_started",
    "queue.stuck_processing",
    "env.deprecated_vars",
    "env.browsers_missing",
    _BROWSER_BINARY,
    "env.browser_proxy",
    "env.gemini_api",
    _UNKNOWN_KEYS,
    "auth.files_present",
    _WIRE_READ,
    _MODEL_CATALOG,
)

_STUCK_THRESHOLD = timedelta(hours=24)
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_NO_CATALOG_DB_SUMMARY = "no catalog database yet (created on first generation or sync)"
_DB_REQUIRED_CHECKS = frozenset(
    {
        "catalog.display_name_missing",
        "catalog.local_file_missing",
        "catalog.sha256_null",
        "db.migration_drift",
        "operations.stuck_started",
        "queue.stuck_processing",
    }
)


@dataclass(frozen=True)
class Finding:
    """One diagnostic result. Row identity is by UUID only — never values."""

    check: str
    severity: Severity
    summary: str
    remediation: str
    row_uuids: tuple[str, ...] = ()


@dataclass(frozen=True)
class DoctorReport:
    """All findings from one run; overall status derives from severities."""

    findings: tuple[Finding, ...]

    @property
    def overall_status(self) -> Literal["ok", "issues"]:
        bad = any(f.severity in ("warn", "fail") for f in self.findings)
        return "issues" if bad else "ok"


def _scrub(text: str) -> str:
    """Strip C0/C1 control chars (ESC/BEL in tampered paths, etc.)."""
    return _CONTROL_CHARS.sub("", text)


def _finding(
    check: str,
    severity: Severity,
    summary: str,
    remediation: str = "",
    row_uuids: Iterable[str] = (),
) -> Finding:
    return Finding(
        check=check,
        severity=severity,
        summary=_scrub(summary),
        remediation=_scrub(remediation),
        row_uuids=tuple(_scrub(str(u)) for u in row_uuids),
    )


def _parse_ts(raw: object) -> datetime | None:
    """Parse a recorder-format ISO-8601 'Z' timestamp; bad input -> None."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


# ---------------------------------------------------------------------------
# Catalog checks (read-only SQL over the open connection)
# ---------------------------------------------------------------------------


def _profile_suffix(counts: Counter[str]) -> str:
    """Per-profile breakdown, appended only when rows span >1 profile.

    Profile names are local user-chosen identifiers (unlike emails) so they
    may appear in output; ``_finding`` still routes them through ``_scrub``.
    Ordered by count descending, then name, for a stable rendering.
    """
    if len(counts) < 2:
        return ""
    parts = ", ".join(
        f"{name}: {n}" for name, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    return f" ({parts})"


def _check_display_name_missing(conn: sqlite3.Connection, settings: Settings) -> list[Finding]:
    rows = conn.execute(
        "SELECT id, profile_name FROM assets WHERE (metadata_json IS NULL"
        " OR json_extract(metadata_json, '$.display_name') IS NULL"
        " OR json_extract(metadata_json, '$.display_name') = '')"
        # The Gemini API gives no name, and `data sync --names` cannot fetch one.
        " AND profile_name != ?",
        (GEMINI_PROFILE,),
    ).fetchall()
    if not rows:
        return []
    ids = [str(row["id"]) for row in rows]
    per_profile = Counter(str(row["profile_name"]) for row in rows)
    summary = f"{len(ids)} asset(s) have no display name{_profile_suffix(per_profile)}"
    if settings.history_prompts == "redacted":
        return [
            _finding(
                "catalog.display_name_missing",
                "info",
                summary,
                "GFLOW_CLI_HISTORY_PROMPTS=redacted suppresses name backfill;"
                " set GFLOW_CLI_HISTORY_PROMPTS=store, then run: gflow data sync --names",
                ids,
            )
        ]
    if len(per_profile) > 1:
        # Sync operates on one profile per run — suggest one command each.
        remediation = "; ".join(
            f"gflow data sync --names --profile {name}" for name in sorted(per_profile)
        )
    else:
        remediation = "gflow data sync --names"
    return [
        _finding(
            "catalog.display_name_missing",
            "warn",
            summary,
            remediation,
            ids,
        )
    ]


def _check_local_file_missing(conn: sqlite3.Connection) -> list[Finding]:
    rows = conn.execute(
        "SELECT asset_id, path, profile_name FROM local_files WHERE storage_provider IS NULL",
    ).fetchall()
    missing: list[str] = []
    per_profile: Counter[str] = Counter()
    example: str | None = None
    for row in rows:
        path = Path(str(row["path"]))
        if not path.exists():
            missing.append(str(row["asset_id"]))
            per_profile[str(row["profile_name"])] += 1
            if example is None:
                example = _cli_helpers.safe_path_text(path)
    if not missing:
        return []
    return [
        _finding(
            "catalog.local_file_missing",
            "warn",
            f"{len(missing)} cataloged local file(s) missing on disk"
            f" (e.g. {example}){_profile_suffix(per_profile)}",
            "gflow data prune --dry-run",
            missing,
        )
    ]


def _check_sha256_null(conn: sqlite3.Connection) -> list[Finding]:
    rows = conn.execute(
        "SELECT asset_id, profile_name FROM local_files"
        " WHERE storage_provider IS NULL AND sha256 IS NULL",
    ).fetchall()
    if not rows:
        return []
    ids = [str(row["asset_id"]) for row in rows]
    per_profile = Counter(str(row["profile_name"]) for row in rows)
    return [
        _finding(
            "catalog.sha256_null",
            "warn",
            f"{len(ids)} local file(s) have no recorded sha256{_profile_suffix(per_profile)}",
            # No command recomputes hashes yet (deferred `doctor fix` scope) —
            # be honest rather than point at sync, which never touches sha256.
            "Re-download or re-generate the asset to refresh its recorded file;"
            " if the file is gone from disk, remove the dead row"
            " (preview with `gflow data prune --dry-run`).",
            ids,
        )
    ]


# ---------------------------------------------------------------------------
# DB integrity checks
# ---------------------------------------------------------------------------


def _check_migration_drift(db_path: Path) -> list[Finding]:
    try:
        inspection = inspect_schema(db_path)
    except (ValueError, DataStoreError) as exc:
        # A tampered schema_migrations row (non-numeric version) raises a raw
        # ValueError from inspect_schema — degrade, never crash.
        return [
            _finding(
                "db.migration_drift",
                "fail",
                f"schema inspection failed ({type(exc).__name__})",
                "Re-run with GFLOW_CLI_LOG_LEVEL=DEBUG for details, or file an issue.",
            )
        ]
    if inspection.newer_than_binary:
        return [
            _finding(
                "db.migration_drift",
                "fail",
                f"database schema (user_version {inspection.user_version})"
                " is newer than this gflow-cli build",
                "uv tool upgrade gflow-cli",
            )
        ]
    if inspection.drift:
        return [
            _finding(
                "db.migration_drift",
                "warn",
                f"database schema (user_version {inspection.user_version})"
                " does not match the packaged migrations",
                "Run any writing gflow command (e.g. `gflow data sync --names`) to"
                " apply migrations, or restore the database from backup if tampered.",
            )
        ]
    return []


def _db_header_is_wal(db_path: Path) -> bool | None:
    """True/False from the SQLite header's write-version byte; None if unreadable.

    The header (offset 18, 1=rollback-journal, 2=WAL) is the only reliable
    signal: ``PRAGMA journal_mode`` reports 'wal' whenever a ``-wal`` sidecar
    exists — even next to a rollback-mode DB — so querying it would make the
    stale-sidecar check vacuous.
    """
    try:
        with db_path.open("rb") as fh:
            header = fh.read(20)
    except OSError:
        return None
    if len(header) < 20 or not header.startswith(b"SQLite format 3\x00"):
        return None
    return header[18] == 2  # noqa: PLR2004 — SQLite file-format write version


def _check_wal_state(
    conn: sqlite3.Connection | None,
    stale_sidecars: tuple[str, ...],
    header_is_wal: bool | None,
    *,
    db_absent: bool = False,
) -> list[Finding]:
    findings: list[Finding] = []
    # Sidecar presence is sampled BEFORE the read-only open. For a WAL-mode
    # database sidecars are NORMAL (any connection — including doctor's own
    # read-only open — creates them and may leave them behind), so they only
    # count as stale when the DB header says the journal mode is NOT WAL.
    # An unreadable header (None) with sidecars still warns — we cannot
    # prove they are benign.
    if stale_sidecars and header_is_wal is not True:
        findings.append(
            _finding(
                "db.wal_state",
                "warn",
                f"stale WAL sidecar file(s) next to the database: {', '.join(stale_sidecars)}",
                "close other gflow processes, then re-run: gflow doctor",
            )
        )
    if db_absent and not findings:
        return [_finding("db.wal_state", "info", _NO_CATALOG_DB_SUMMARY)]
    if conn is not None:
        # quick_check, never integrity_check — same corruption coverage minus
        # the expensive index-content scan.
        rows = conn.execute("PRAGMA quick_check").fetchall()
        results = [str(row[0]) for row in rows]
        if results != ["ok"]:
            findings.append(
                _finding(
                    "db.wal_state",
                    "fail",
                    f"PRAGMA quick_check reported {len(results)} anomaly(ies)",
                    "Restore the database from a backup, or export what you can and"
                    " rebuild (`gflow data prune --dry-run` to inspect).",
                )
            )
    return findings


# ---------------------------------------------------------------------------
# Stuck-work checks (24h threshold — see module docstring)
# ---------------------------------------------------------------------------


def _stuck_ids(rows: Iterable[sqlite3.Row], id_col: str, ts_col: str) -> list[str]:
    now = datetime.now(UTC)
    stuck: list[str] = []
    for row in rows:
        ts = _parse_ts(row[ts_col])  # NOSONAR - sqlite3.Row takes a column name
        if ts is not None and now - ts > _STUCK_THRESHOLD:
            stuck.append(str(row[id_col]))  # NOSONAR - sqlite3.Row takes a column name
    return stuck


def _check_stuck_started(conn: sqlite3.Connection) -> list[Finding]:
    rows = conn.execute(
        "SELECT id, started_at FROM operations WHERE status = 'started' AND completed_at IS NULL",
    ).fetchall()
    stuck = _stuck_ids(rows, "id", "started_at")
    if not stuck:
        return []
    return [
        _finding(
            "operations.stuck_started",
            "warn",
            f"{len(stuck)} operation(s) stuck in 'started' for over 24h",
            "gflow data errors prune",
            stuck,
        )
    ]


def _check_stuck_processing(conn: sqlite3.Connection) -> list[Finding]:
    rows = conn.execute(
        "SELECT task_id, claimed_at FROM generation_queue WHERE status = 'processing'",
    ).fetchall()
    stuck = _stuck_ids(rows, "task_id", "claimed_at")
    if not stuck:
        return []
    return [
        _finding(
            "queue.stuck_processing",
            "warn",
            f"{len(stuck)} queue task(s) stuck in 'processing' for over 24h",
            "gflow data prune --dry-run",
            stuck,
        )
    ]


# ---------------------------------------------------------------------------
# Environment / auth checks
# ---------------------------------------------------------------------------


def _check_deprecated_vars(settings: Settings) -> list[Finding]:
    successors = {
        "GFLOW_CLI_PREFER_CLASSIC": "GFLOW_CLI_UI_MODE",
        "GFLOW_CLI_FORCE_AGENT_UI": "GFLOW_CLI_UI_MODE",
        "GFLOW_CLI_HEADLESS": "GFLOW_CLI_BROWSER_VISIBILITY",
        "GEMINI_API_KEY": None,
    }
    findings: list[Finding] = []
    for var, successor in successors.items():
        if os.environ.get(var):
            if var == "GFLOW_CLI_HEADLESS":
                remediation = f"unset {var} and use {successor} instead (false now means auto)"
            elif successor:
                remediation = f"unset {var} and use {successor} instead"
            else:
                remediation = f"unset {var} (no longer read by gflow-cli)"
            findings.append(
                _finding(
                    "env.deprecated_vars",
                    "warn",
                    f"deprecated environment variable {var} is set",
                    remediation,
                )
            )
    env_db = paths.env_db_path()
    if env_db and env_db.expanduser().resolve() != settings.resolved_db_path().resolve():
        findings.append(
            _finding(
                "env.deprecated_vars",
                "warn",
                "GFLOW_CLI_DB_PATH disagrees with the resolved settings database path",
                "unset GFLOW_CLI_DB_PATH or point it at"
                f" {_cli_helpers.safe_path_text(settings.resolved_db_path())}",
            )
        )
    return findings


def _check_browsers_missing(settings: Settings) -> list[Finding]:
    # A configured binary is what every launch uses, so Playwright's bundled build is not
    # needed and telling the user to download it would be advice for a browser they do not
    # run (CHROME_BINARY).
    if browser_manager.installed_chromium_version() is not None:
        return []
    try:
        if browser_manager.configured_browser_binary() is not None:
            return []
    except ConfigurationError:
        # `env.browser_binary` reports the bad value and what to do about it; recommending
        # a bundled Chromium download here would contradict it, and it cannot repair an
        # override that names a missing file. The check still runs (no exception reaches
        # the runner's guard), it just has nothing of its own to add.
        return []
    if _is_gemini_only(settings):
        return [
            _finding(
                "env.browsers_missing",
                "info",
                "Playwright Chromium is not installed; only Flow needs it",
                "playwright install chromium",
            )
        ]
    return [
        _finding(
            "env.browsers_missing",
            "warn",
            "Playwright Chromium is not installed",
            "playwright install chromium",
        )
    ]


def _check_browser_binary() -> list[Finding]:
    """Report CHROME_BINARY: the browser every launch drives when it is set."""
    try:
        binary = browser_manager.configured_browser_binary()
    except ConfigurationError as exc:
        return [_finding(_BROWSER_BINARY, "warn", str(exc), "point it at a browser")]
    if binary is None:
        return [
            _finding(
                _BROWSER_BINARY,
                "pass",
                "no browser binary configured (CHROME_BINARY)",
            )
        ]
    return [_finding(_BROWSER_BINARY, "info", f"browser binary {binary}")]


def _check_browser_proxy(settings: Settings) -> list[Finding]:
    """Report GFLOW_CLI_BROWSER_PROXY (#1036): info when set, never flipping status."""
    if not settings.browser_proxy:
        return [
            _finding("env.browser_proxy", "pass", "no browser proxy set (GFLOW_CLI_BROWSER_PROXY)")
        ]
    return [
        _finding(
            "env.browser_proxy",
            "info",
            f"browser proxy {settings.browser_proxy}",
            "sign in, renew and generate through this same proxy, and point HTTPS_PROXY at it too",
        )
    ]


def _has_gemini_key(settings: Settings) -> bool:
    key = settings.gemini_media_api_key
    return key is not None and bool(key.get_secret_value())


def _is_gemini_only(settings: Settings) -> bool:
    """A Gemini key and no Flow profile: what only Flow needs is not a finding to act on."""
    return _has_gemini_key(settings) and not profile_store.list_profiles()


def _check_gemini_api(settings: Settings) -> list[Finding]:
    """Offline: whether the Gemini API image key is set and interactions are stored."""
    has_key = _has_gemini_key(settings)
    storage = "on" if settings.gemini_store else "off"
    return [
        _finding(
            "env.gemini_api",
            "info" if has_key else "pass",
            f"Gemini API: {'key set' if has_key else 'no key set'}"
            f" (GFLOW_CLI_GEMINI_MEDIA_API_KEY), interaction storage {storage}",
        )
    ]


def _check_unknown_keys() -> list[Finding]:
    """Flag gflow-looking keys in either .env file that nothing reads (#1726), plus
    ``GFLOW_CLI_HOME`` in ``<home>/.env`` (#1746); names only."""
    local = config_store.env_paths()[1]
    flag = config_store.env_file_flag()
    findings = [
        _finding(
            _UNKNOWN_KEYS,
            "warn",
            f"unknown key {key} in {_cli_helpers.safe_path_text(Path(path))}",
            f"correct its spelling (`gflow config list --all` lists the keys) or remove it: "
            f"gflow config unset {shlex.quote(key)}"
            f"{' --local' if Path(path) == local else ''}{flag}",
        )
        for key, path in config_store.unknown_keys()
    ]
    home_env = config_store.ineffective_home_env_path()
    if home_env is not None:
        findings.append(
            _finding(
                _UNKNOWN_KEYS,
                "warn",
                f"GFLOW_CLI_HOME in {_cli_helpers.safe_path_text(home_env)} has no effect"
                " (the home is resolved before that file is read)",
                f"remove it with `gflow config unset GFLOW_CLI_HOME{flag}`; set GFLOW_CLI_HOME"
                f" in the environment or {'the --env-file file' if flag else './.env'}"
                " (--local) instead",
            )
        )
    return findings


def _check_log_secrets() -> list[Finding]:
    """Session values that gflow before v0.123.0 left in Claude Desktop's MCP logs."""
    results = [log_secrets.scan(path) for path in log_secrets.client_logs()]
    holding = [r for r in results if r.values]
    if holding:
        return [
            _finding(
                _LOG_SECRETS,
                "warn",
                f"{len(holding)} gflow log(s) of Claude Desktop hold session cookies, tokens or "
                "signed links",
                "close Claude Desktop, then run `gflow logs clean --yes`; do not share these logs",
            )
        ]
    if unread := [r for r in results if r.error]:
        return [
            _finding(
                _LOG_SECRETS,
                "info",
                f"{len(unread)} gflow log(s) of Claude Desktop could not be read",
            ),
        ]
    return [
        _finding(
            _LOG_SECRETS,
            "pass",
            f"no session values in {len(results)} gflow log(s) of Claude Desktop; "
            "check logs you saved elsewhere with `gflow logs clean --file PATH`",
        )
    ]


def _check_auth_files_present(settings: Settings) -> list[Finding]:
    profiles = profile_store.list_profiles()
    if _is_gemini_only(settings):
        return [
            _finding(
                "auth.files_present",
                "info",
                "no Flow auth profiles; image generation with --provider gemini needs none",
            )
        ]
    if not profiles:
        return [
            _finding(
                "auth.files_present",
                "warn",
                "no auth profiles found",
                "gflow auth login",
            )
        ]
    # ponytail: counts only — profile emails/names never appear in findings.
    missing = sum(1 for profile in profiles if not profile.cookies_present)
    if missing:
        return [
            _finding(
                "auth.files_present",
                "warn",
                f"{missing} of {len(profiles)} profile(s) have no saved cookies",
                "gflow auth login",
            )
        ]
    return []


_WIRE_HINTS = {
    "signed_out_shell": "Flow did not accept the saved session; check it with: gflow auth status",
    "http_401": "Flow did not accept the saved session; check it with: gflow auth status",
    "store_unreadable": "the profile's cookies could not be read - Chrome has it open, or it"
    " has no saved session; close Chrome on it, or run: gflow auth login",
    "disabled": "the direct read is off (GFLOW_CLI_WIRE_READS=0, or the macOS default);"
    " credits read through the browser",
    "proxy_configured": "the direct read is skipped while a proxy is configured"
    " (GFLOW_CLI_BROWSER_PROXY, or an environment/system proxy); credits and media trash"
    " read through the browser",
    "throttled": "Flow is throttling this account; wait a minute, then re-run: gflow doctor",
    "account_mismatch": "a failed `gflow auth login --account` marked this profile, and every"
    " command refuses it (exit 38); sign in as the required account with: gflow auth login"
    " --account <email>",
}


def _default_profile(profile: str | None = None) -> tuple[str | None, str]:
    """The profile to probe (``profile``, else the default), or ``None`` and a hint."""
    try:
        return profile_store.resolve_profile(profile), ""
    except profile_store.NoProfilesError:
        return None, "create one with: gflow auth login"
    except profile_store.NoDefaultProfileError:
        return None, "set a default with: gflow auth use <name>"


def _check_wire_read(settings: Settings) -> list[Finding]:
    """The direct credit read's health for the default profile (G6, #1229).

    Only ``accepted`` passes; ``account_mismatch`` warns (exit 33), because every command
    refuses that profile (#773). Every other status is ``info``, never flipping exit 33: the
    browser read still answers in each, and a state that follows from Chrome being open, the
    network, or a deliberate setting is not a defect. Status and build label only.
    """
    name, hint = _default_profile()
    if name is None:
        status, build = "no_profile", None
    else:
        result = asyncio.run(flow_wire.health(settings.profile_subdir(name), settings))
        status, build = str(result["status"]), result["build"]
    summary = f"status={status} build={build or 'unknown'} (direct credits read, default profile)"
    if status == "accepted":
        return [_finding(_WIRE_READ, "pass", summary)]
    if status == "account_mismatch":  # #773: the profile is refused, not degraded
        return [_finding(_WIRE_READ, "warn", summary, _WIRE_HINTS[status])]
    hint = hint or _WIRE_HINTS.get(
        status,
        "credits fall back to the browser read; for details re-run with GFLOW_CLI_LOG_LEVEL=DEBUG",
    )
    return [_finding(_WIRE_READ, "info", summary, hint)]


_CATALOG_HINTS = {
    **_WIRE_HINTS,
    "disabled": "the direct read is off (GFLOW_CLI_WIRE_READS=0, or the macOS default);"
    " set GFLOW_CLI_WIRE_READS=1 to compare Flow's model catalog",
    "proxy_configured": "the direct read is skipped while a proxy is configured"
    " (GFLOW_CLI_BROWSER_PROXY, or an environment/system proxy); the model catalog is not"
    " compared",
}


def check_model_catalog(
    settings: Settings, profile: str | None = None, *, today: date | None = None
) -> list[Finding]:
    """Flow's live model catalog against gflow's mapping (#1550), read for ``profile``.

    At most one shell GET and one ``HTrJv`` POST under the direct read's rules (default profile
    unless named; the nightly canary names its own). ``warn`` only for a
    :attr:`model_catalog.Drift.BREAK`; any other difference is ``info``, since no user can act
    on it. A catalog that could not be read is ``info``: nothing was compared.
    """
    if not settings.wire_reads:
        reason = "direct reads are off (GFLOW_CLI_WIRE_READS=0, or the macOS default)"
        return [_finding(_MODEL_CATALOG, "info", f"skipped: {reason}")]
    name, hint = _default_profile(profile)
    if name is None:
        return [_finding(_MODEL_CATALOG, "info", "skipped: no profile to read with", hint)]
    profile_dir = settings.profile_subdir(name)
    try:
        payload = asyncio.run(flow_wire.read_model_catalog(profile_dir))
    except flow_wire.WireReadUnavailable as exc:
        hint = _CATALOG_HINTS.get(exc.reason.value, "")
        return [_finding(_MODEL_CATALOG, "info", f"skipped: catalog read {exc.reason}", hint)]
    except (RateLimitError, NetworkError):
        summary = "skipped: catalog read throttled"
        return [_finding(_MODEL_CATALOG, "info", summary, _CATALOG_HINTS["throttled"])]
    except SecurityError:
        raise
    except Exception as exc:  # noqa: BLE001 - as flow_wire.health: report, never fail doctor
        log.warning("doctor.catalog_read_unexpected", error_type=type(exc).__name__)
        return [_finding(_MODEL_CATALOG, "info", "skipped: catalog read unexpected")]
    families = model_catalog.parse_htrjv_families(payload)
    model_catalog_svc.record_families(
        profile_dir, families, listed=model_catalog.listed_keys(payload)
    )
    diffs = model_catalog.classify_catalog(families, today=today or date.today())
    if not diffs:
        return [_finding(_MODEL_CATALOG, "pass", f"{len(families)} families, all mapped")]
    lines = "; ".join(d.line for d in diffs)
    # An unreadable cost is a catalog shape change, which a newer gflow fixes: not a price.
    if all(
        d.kind is model_catalog.Drift.PRICE and not d.line.endswith("unreadable") for d in diffs
    ):
        summary = (
            f"Flow's credit prices changed ({lines}); --max-credits still caps by Flow's quote"
        )
        return [_finding(_MODEL_CATALOG, "info", summary)]
    summary = f"{len(diffs)} difference(s) from gflow's model mapping: {lines}"
    severity = "warn" if any(d.kind is model_catalog.Drift.BREAK for d in diffs) else "info"
    update = "gflow may be behind Flow's model list; check for a newer gflow: gflow update --check"
    return [_finding(_MODEL_CATALOG, severity, summary, update)]


_COMPOSER = "composer.served"
_COMPOSER_NOTES: dict[str, tuple[Severity, str]] = {
    "classic": ("pass", ""),
    "direct_command": (
        "info",
        "Flow's agent-centric composer (#2109); generation runs through its / command menu and"
        " stops with exit 11 unless GFLOW_CLI_AGENT_CENTRIC_COMPOSER=1 accepts its unmeasured cost",
    ),
    "agent_mode": (
        "info",
        "Flow's agent mode is on; a run that needs the classic composer switches it off first",
    ),
    "agent_panel": (
        "info",
        "Flow's agent panel is open; a run that needs the classic composer closes it and"
        " switches agent mode off first",
    ),
    "agent_only": (
        "info",
        "this load served the agent-only composer: text-to-image and text-to-video only;"
        " see gflow capabilities",
    ),
    "unknown": (
        "warn",
        "no known composer rendered; ask the account owner to start Chrome by hand on the"
        ' profile (`chrome --user-data-dir="<profile_dir>" --password-store=basic'
        " https://flow.google.com/`, adding --use-mock-keychain on macOS; `gflow auth list"
        " --json` shows profile_dir; KNOWN_ISSUES gives the Chrome path per platform), open the"
        " project in that browser, close it, then re-run:"
        " gflow doctor --composer PROJECT_ID. `gflow auth open --profile <name>` is the"
        " alternative; it has not been measured for Google's \"Confirm it's you\" screen",
    ),
}


async def read_composer(settings: Settings, profile: str, project_id: str) -> str:
    """The composer Flow serves ``profile`` on ``project_id``, no click on the page (#1386).

    Opens the profile's browser under its lease. Shared by the CLI check and its MCP twin.
    """
    from gflow_cli.api.client import FlowApiClient  # noqa: PLC0415 - browser stack on demand

    visibility = _cli_helpers.ui_surface_visibility(settings, "doctor composer")
    async with FlowApiClient(
        profile_dir=settings.profile_subdir(profile), visibility=visibility
    ) as client:
        return await client.read_composer(project_id)


def check_composer(
    settings: Settings, project_id: str, profile: str | None = None
) -> list[Finding]:
    """Opt-in (``--composer``): one finding naming the composer of one project page load."""
    name, hint = _default_profile(profile)
    if name is None:
        return [_finding(_COMPOSER, "warn", "skipped: no profile to read with", hint)]
    try:
        verdict = asyncio.run(read_composer(settings, name, project_id))
    except GFlowError as exc:
        # A typed refusal (a missing project, a signed-out session, a locked profile, no
        # display) names its own cause and remedy; "could not run, file an issue" would not.
        summary = f"{exc.title}: {redact_sensitive_text(exc.detail or '')[:300]}"
        return [_finding(_COMPOSER, "fail", summary, exc.remediation or "")]
    severity, note = _COMPOSER_NOTES[verdict]
    return [_finding(_COMPOSER, severity, f"composer={verdict} (project {project_id})", note)]


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def _require(conn: sqlite3.Connection | None) -> sqlite3.Connection:
    if conn is None:
        msg = "database could not be opened read-only"
        raise DataStoreError(msg)
    return conn


def _guarded(check_id: str, fn: Callable[[], list[Finding]]) -> list[Finding]:
    try:
        results = fn()
    except Exception as exc:  # noqa: BLE001 — doctor must never crash on a damaged DB
        log.debug("doctor_check_failed", check=check_id, exc_info=True)
        return [
            _finding(
                check_id,
                "fail",
                f"check could not run ({type(exc).__name__})",
                "Re-run with GFLOW_CLI_LOG_LEVEL=DEBUG for details, or file an issue.",
            )
        ]
    return results or [_finding(check_id, "pass", "ok")]


def _db_not_created(db_path: Path) -> bool:
    """True only when ``db_path`` does not exist yet (not for dangling symlinks or EACCES)."""
    try:
        db_path.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def run_all(
    db_path: Path,
    settings: Settings,
    *,
    composer_project: str | None = None,
    profile: str | None = None,
) -> DoctorReport:
    """Run every check read-only against ``db_path`` and the environment.

    ``composer_project`` adds the opt-in browser check ``composer.served`` (#1386), read with
    ``profile`` (default: the default profile).
    """
    stale_sidecars = tuple(
        suffix for suffix in ("-wal", "-shm") if db_path.with_name(db_path.name + suffix).exists()
    )
    db_absent = _db_not_created(db_path)
    header_is_wal = None if db_absent else _db_header_is_wal(db_path)
    store: DataStore | None = None
    if not db_absent:
        try:
            store = DataStore.open_readonly(db_path)
        except DataStoreError:
            store = None  # per-DB checks degrade to fail findings via _require

    try:
        conn = store.conn if store is not None else None
        checks: tuple[tuple[str, Callable[[], list[Finding]]], ...] = (
            (
                "catalog.display_name_missing",
                lambda: _check_display_name_missing(_require(conn), settings),
            ),
            ("catalog.local_file_missing", lambda: _check_local_file_missing(_require(conn))),
            ("catalog.sha256_null", lambda: _check_sha256_null(_require(conn))),
            ("db.migration_drift", lambda: _check_migration_drift(db_path)),
            (
                "db.wal_state",
                lambda: _check_wal_state(conn, stale_sidecars, header_is_wal, db_absent=db_absent),
            ),
            ("operations.stuck_started", lambda: _check_stuck_started(_require(conn))),
            ("queue.stuck_processing", lambda: _check_stuck_processing(_require(conn))),
            ("env.deprecated_vars", lambda: _check_deprecated_vars(settings)),
            ("env.browsers_missing", lambda: _check_browsers_missing(settings)),
            (_BROWSER_BINARY, _check_browser_binary),
            ("env.browser_proxy", lambda: _check_browser_proxy(settings)),
            ("env.gemini_api", lambda: _check_gemini_api(settings)),
            (_UNKNOWN_KEYS, _check_unknown_keys),
            (_LOG_SECRETS, _check_log_secrets),
            ("auth.files_present", lambda: _check_auth_files_present(settings)),
            (_WIRE_READ, lambda: _check_wire_read(settings)),
            (_MODEL_CATALOG, lambda: check_model_catalog(settings)),
        )
        findings: list[Finding] = []
        for check_id, fn in checks:
            if db_absent and check_id in _DB_REQUIRED_CHECKS:
                findings.append(_finding(check_id, "info", _NO_CATALOG_DB_SUMMARY))
            else:
                findings.extend(_guarded(check_id, fn))
        if composer_project is not None:
            findings.extend(
                _guarded(_COMPOSER, lambda: check_composer(settings, composer_project, profile))
            )
    finally:
        if store is not None:
            store.close()
    return DoctorReport(findings=tuple(findings))
