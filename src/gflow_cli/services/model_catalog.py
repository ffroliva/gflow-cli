"""Runtime model-catalog service: live HTrJv read, 24 h snapshot, static fallback (#1375).

``gflow models`` and MCP ``gflow_list_models`` read retirement dates from Flow's live ``HTrJv``
catalog via :func:`gflow_cli.api.flow_wire.read_model_catalog` (no browser fallback), caching
parsed family-level fields per profile for 24 hours under ``GFLOW_CLI_HOME`` with owner-only
permissions (``0600`` on POSIX, owner-only DACL on Windows) and atomic replacement.

Generation paths call :func:`resolve_local_catalog` / :func:`retires_on_local`, which consult
only the local snapshot and static table — never the network and never a browser.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import sys
import time
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import structlog

from gflow_cli import profile_store, winsec
from gflow_cli.api import flow_wire
from gflow_cli.api.model_catalog import (
    SNAPSHOT_TTL,
    CatalogResolution,
    CatalogSnapshot,
    CatalogSource,
    check_retirement,
    listed_keys,
    parse_htrjv_families,
)
from gflow_cli.auth.cookies import require_in_home
from gflow_cli.config import Settings, get_settings
from gflow_cli.errors import NetworkError, RateLimitError, SecurityError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from pathlib import Path

    from gflow_cli.api.image import Model as ImageModel
    from gflow_cli.api.model_catalog import ModelFamily
    from gflow_cli.api.video import VideoModel

log = structlog.get_logger(__name__)

SNAPSHOT_FILENAME = ".gflow_model_catalog.json"
_MAX_SNAPSHOT_BYTES = 256 * 1024


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _snapshot_path(profile_dir: Path) -> Path:
    return profile_dir / SNAPSHOT_FILENAME


def _open_owner_only(path: Path) -> int | None:
    if sys.platform == "win32":
        winsec.create_owner_only_file(str(path))
        return None
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)


def load_snapshot(
    profile_dir: Path,
    *,
    now: datetime | None = None,
    ttl: timedelta = SNAPSHOT_TTL,
) -> CatalogSnapshot | None:
    """Load this profile's local snapshot when present, valid, inside home, and fresh."""
    try:
        require_in_home(profile_dir)
    except SecurityError:
        return None
    target = _snapshot_path(profile_dir)
    try:
        if target.is_symlink() or not target.is_file():
            return None
        if target.stat().st_size > _MAX_SNAPSHOT_BYTES:
            return None
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    snapshot = CatalogSnapshot.from_dict(raw)
    if snapshot is None or not snapshot.is_fresh(now=now or _utc_now(), ttl=ttl):
        return None
    return snapshot


def save_snapshot(profile_dir: Path, snapshot: CatalogSnapshot) -> bool:
    """Persist *snapshot* (parsed fields only) atomically with owner-only permissions."""
    require_in_home(profile_dir)
    if not profile_dir.is_dir():
        return False
    target = _snapshot_path(profile_dir)
    if target.is_symlink():
        log.warning("model_catalog.snapshot_symlink_refused")
        return False
    payload = json.dumps(snapshot.to_dict(), indent=2) + "\n"
    staging = profile_dir / f".{SNAPSHOT_FILENAME}.{secrets.token_hex(8)}.tmp"
    try:
        fd = _open_owner_only(staging)
        with open(staging if fd is None else fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
        try:
            os.replace(staging, target)
        except PermissionError:
            time.sleep(0.05)
            os.replace(staging, target)
    except OSError as exc:
        log.warning("model_catalog.snapshot_write_failed", error=type(exc).__name__)
        return False
    finally:
        with contextlib.suppress(OSError):
            staging.unlink(missing_ok=True)
    return True


def _persist_snapshot(profile_dir: Path, snapshot: CatalogSnapshot, observed: datetime) -> bool:
    """Persist *snapshot* unless an incomplete reply would replace a fresh complete one."""
    if not snapshot.families and not snapshot.listed:
        return False
    if snapshot.listed is None:
        cached = load_snapshot(profile_dir, now=observed)
        if cached is not None and cached.listed is not None:
            log.debug("model_catalog.keep_complete_snapshot")
            return False
    return save_snapshot(profile_dir, snapshot)


def record_families(
    profile_dir: Path,
    families: Sequence[ModelFamily],
    *,
    listed: frozenset[str],
    observed_at: datetime | None = None,
) -> bool:
    """Persist parsed *families* into *profile_dir*'s snapshot when readable or complete.

    ``listed``: :func:`~gflow_cli.api.model_catalog.listed_keys` of the reply they came from;
    left unset in the snapshot when the reply is incomplete, so it never proves absence.
    """
    observed = observed_at or _utc_now()
    snapshot = CatalogSnapshot.from_families(families, observed_at=observed, listed=listed)
    return _persist_snapshot(profile_dir, snapshot, observed)


def _profile_dir_for(profile: str | None, settings: Settings) -> Path | None:
    try:
        name = profile_store.resolve_profile(profile)
    except (profile_store.NoProfilesError, profile_store.NoDefaultProfileError):
        return None
    return settings.profile_subdir(name)


def resolve_local_catalog(
    profile_dir: Path | None,
    *,
    now: datetime | None = None,
) -> CatalogResolution:
    """Resolve retirement dates from local snapshot + static fallback (no network/browser)."""
    return _snapshot_resolution(
        load_snapshot(profile_dir, now=now) if profile_dir is not None else None
    )


def retires_on_local(
    model: VideoModel | ImageModel,
    *,
    profile_dir: Path | None = None,
    profile_name: str | None = None,
    now: datetime | None = None,
) -> date | None:
    """Generation-path retirement lookup: local snapshot if fresh, else static (no network)."""
    resolved_dir = profile_dir
    if resolved_dir is None and profile_name:
        resolved_dir = get_settings().profile_subdir(profile_name)
    return resolve_local_catalog(resolved_dir, now=now).retires_on(model)


def check_request_models(
    profile_dir: Path,
    models: Iterable[VideoModel | ImageModel | None],
    *,
    today: date | None = None,
    warn: bool = False,
) -> None:
    """Refuse a request whose model Flow has retired, before the route does anything (#2068).

    A route calls this once, before it creates a project or a character, uploads or submits;
    all but ``character create``, whose caller holds the client, call it before the browser
    opens. The client only warns at submit, so a snapshot refreshed during a run never refuses
    what is left of it. ``warn=True`` is for a route that never reaches that warning.
    """
    resolution = resolve_local_catalog(profile_dir)
    for model in dict.fromkeys(models):
        if model is not None:
            check_retirement(model, today=today or date.today(), resolution=resolution, warn=warn)


def _snapshot_resolution(snapshot: CatalogSnapshot | None) -> CatalogResolution:
    if snapshot is None:
        return CatalogResolution.static()
    if not snapshot.families:  # no date in it: every date shown is the static table's
        return CatalogResolution(CatalogSource.STATIC, observed_at=None, snapshot=snapshot)
    return CatalogResolution(
        source=CatalogSource.LIVE,
        observed_at=snapshot.observed_at,
        snapshot=snapshot,
    )


def _commit_live_payload(
    profile_dir: Path, payload: object, observed: datetime
) -> CatalogResolution | None:
    families = parse_htrjv_families(payload)
    snapshot = CatalogSnapshot.from_families(
        families, observed_at=observed, listed=listed_keys(payload)
    )
    if not snapshot.families and not snapshot.listed:
        log.debug("model_catalog.wire_empty")
        return None
    if snapshot.listed is None:
        log.debug("model_catalog.wire_incomplete", family_count=len(snapshot.families))
        if not _persist_snapshot(profile_dir, snapshot, observed):
            return None
        return _snapshot_resolution(snapshot)
    save_snapshot(profile_dir, snapshot)
    return _snapshot_resolution(snapshot)


async def _read_live(
    profile_dir: Path,
    *,
    settings: Settings,
    observed: datetime,
) -> CatalogResolution | None:
    try:
        payload = await flow_wire.read_model_catalog(profile_dir, settings=settings)
    except flow_wire.WireReadUnavailable as exc:
        log.debug("model_catalog.wire_fallback", reason=exc.reason.value)
        return None
    except (RateLimitError, NetworkError) as exc:
        log.debug("model_catalog.wire_fallback", reason=type(exc).__name__)
        return None
    except SecurityError:
        raise
    except Exception as exc:  # noqa: BLE001 - catalog inspection degrades cleanly to snapshot/static
        log.warning("model_catalog.wire_unexpected", error_type=type(exc).__name__)
        return None
    return _commit_live_payload(profile_dir, payload, observed)


async def resolve_catalog(
    *,
    profile: str | None = None,
    refresh: bool = False,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> CatalogResolution:
    """Resolve retirement dates via snapshot / page-free ``HTrJv`` read / static fallback.

    Never launches a browser. When ``refresh`` is False and a fresh (<24 h) snapshot exists,
    returns it without touching the network. Otherwise tries one direct ``HTrJv`` read when
    ``wire_reads`` is enabled, falling back to any fresh snapshot and then the static table.
    """
    active = settings or get_settings()
    clock_now = now or _utc_now()
    profile_dir = _profile_dir_for(profile, active)
    if profile_dir is None:
        return CatalogResolution.static()
    cached = load_snapshot(profile_dir, now=clock_now)
    if not refresh and cached is not None:
        log.debug("model_catalog.snapshot_hit")
        return _snapshot_resolution(cached)
    if active.wire_reads:
        live = await _read_live(profile_dir, settings=active, observed=clock_now)
        if live is not None:
            return live
    return _snapshot_resolution(cached)
