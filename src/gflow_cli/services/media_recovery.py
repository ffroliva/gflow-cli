"""Fetch an already-generated asset by media id and record it locally (#865, #871).

Joins three pieces that already exist: the catalog row an orphaned asset always has,
the per-clip recovery in :mod:`gflow_cli.api.transports.migrated_recover`, and the
``local_files`` write that stops ``gflow data list`` reporting ``copy_count: 0`` for a
file that is now on disk.

Spends no credits — the generation it retrieves has already been billed.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from gflow_cli.config import get_settings
from gflow_cli.data.models import AssetKind, AssetLookup, LocalFileRecord, OperationStatus
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import AuthMissingError, ConfigurationError, DataStoreError, free_read

log = structlog.get_logger(__name__)

_ROUTE = "data.download"
_ROUTE_DATA_MEDIA = "data.media"

__all__ = ["MediaCheck", "_ROUTE_DATA_MEDIA", "check_media", "download_media", "resolve_asset"]


@dataclass(frozen=True)
class DownloadedMedia:
    """Result of a recovery run, for the CLI and the MCP tool to report."""

    media_id: str
    workflow_id: str
    profile_name: str
    project_id: str
    path: Path
    bytes: int


@dataclass(frozen=True)
class MediaCheck:
    """Flow's generation status and the local copy state for one catalogued clip."""

    media_id: str
    profile_name: str
    project_id: str
    state: str
    flow_status: int | None
    workflow_id: str | None
    failure_message: str | None
    local_state: str
    catalog_status: str
    local_files: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        """JSON shape shared by the CLI and MCP tool."""
        return {
            "media_id": self.media_id,
            "state": self.state,
            "profile": self.profile_name,
            "project_id": self.project_id,
            "workflow_id": self.workflow_id,
            "flow_status": self.flow_status,
            "failure_message": self.failure_message,
            "local_state": self.local_state,
            "catalog_status": self.catalog_status,
            "local_files": list(self.local_files),
        }


def resolve_asset(media_id: str, *, profile: str | None, route: str) -> AssetLookup:
    """The catalog row for *media_id*, scoped to *profile* when given.

    Shared by ``gflow data media`` and ``gflow data download`` so the two agree on what
    "no such media" and "ambiguous across profiles" mean. ``route`` tags the raised
    :class:`DataStoreError` with the caller's command.
    """
    matches = find_asset_matches(media_id, profile=profile)
    if not matches:
        suffix = f" (profile={profile!r})" if profile is not None else ""
        raise DataStoreError(detail=f"No local media record found: {media_id}{suffix}", route=route)
    if profile is None and len(matches) > 1:
        candidates = sorted({f"{m.profile_name} ({m.kind.value})" for m in matches})
        raise DataStoreError(
            detail=(
                f"Media {media_id!r} exists under multiple profiles: "
                f"{candidates}. Pass --profile NAME to disambiguate."
            ),
            route=route,
        )
    return matches[0]


def find_asset_matches(media_id: str, *, profile: str | None) -> list[AssetLookup]:
    """Return catalog matches using the repository lookup shared with recovery."""
    settings = get_settings()
    with DataStore.open(settings.resolved_db_path()) as store:
        repo = DataRepository(store)
        if profile is not None:
            match = repo.get_asset_by_flow_media_id(profile, media_id)
            return [match] if match is not None else []
        return repo.find_assets_by_flow_media_id(media_id)


def _require_video_project(asset: AssetLookup, *, route: str, command: str) -> str:
    """Validate the catalog facts required by both media check and recovery."""
    if asset.kind is not AssetKind.VIDEO:
        raise ConfigurationError(
            detail=(
                f"Media {asset.flow_media_id!r} is {asset.kind.value}, and `{command}` "
                "supports video only. The signed status record comes from the "
                "clip's own route; image routes do not carry one. See issue #877."
            ),
            remediation_hint=(
                "Nothing to retry — this is a capability gap, not a fault. Open the "
                "image in Flow and save it from there, or pass a video media id. "
                "`gflow data list images` shows which rows are images."
            ),
            route=route,
        )
    if not asset.flow_project_id:
        raise DataStoreError(
            detail=(
                f"Media {asset.flow_media_id!r} has no project id in the catalog, so its "
                "clip route cannot be built. Re-run `gflow data sync` for the owning project."
            ),
            route=route,
        )
    return asset.flow_project_id


def _session_dir(profile_name: str) -> Path:
    """The profile's session directory; a typed error, never a process exit, when absent."""
    path = get_settings().profile_subdir(profile_name)
    if not path.exists():
        raise AuthMissingError(
            f"No session for profile '{profile_name}'.",
            remediation_hint=f"Run `gflow auth login --profile {profile_name}` first.",
        )
    return path


async def check_media(*, media_id: str, profile: str | None) -> MediaCheck:
    """Check a catalogued clip against Flow's route record, without downloading it."""
    from gflow_cli.api.client import FlowApiClient  # noqa: PLC0415 - import cycle
    from gflow_cli.api.transports.migrated_recover import read_clip_record  # noqa: PLC0415

    asset = resolve_asset(media_id, profile=profile, route=_ROUTE_DATA_MEDIA)
    project_id = _require_video_project(
        asset, route=_ROUTE_DATA_MEDIA, command="gflow data media --check"
    )

    settings = get_settings()
    profile_dir = _session_dir(asset.profile_name)
    with free_read():
        async with FlowApiClient(profile_dir=profile_dir) as client:
            record = await read_clip_record(client.page, project_id=project_id, media_id=media_id)

    if record is None:
        state, failure_message = "not_found_on_flow", None
        flow_status, workflow_id = None, asset.flow_workflow_id
    elif record.is_done:
        state, failure_message = "generated", None
        flow_status, workflow_id = record.status, record.workflow_id
    elif record.is_running:
        state, failure_message = "still_running", None
        flow_status, workflow_id = record.status, record.workflow_id
    elif record.status is None:
        state, failure_message = "unknown", None
        flow_status, workflow_id = None, record.workflow_id
    else:
        state = "failed"
        failure_message = record.failure_message
        flow_status, workflow_id = record.status, record.workflow_id

    with DataStore.open(settings.resolved_db_path()) as store:
        operation = DataRepository(store).get_operation_for_output_asset(
            asset.profile_name, media_id, None
        )

    # Read the row again: a recovery may have committed a file during the Flow read.
    asset = resolve_asset(media_id, profile=asset.profile_name, route=_ROUTE_DATA_MEDIA)
    existing_files = tuple(
        str(local.path)
        for local in asset.local_files
        if local.path is not None and local.path.is_file()
    )
    if existing_files:
        local_state = "stored"
    elif asset.status.endswith("_SUCCESSFUL"):
        local_state = "generated_not_stored"
    elif (
        operation is not None and operation.status is OperationStatus.FAILED
    ) or asset.status.endswith("_FAILED"):
        local_state = "failed"
    elif asset.status in {"pending", "MEDIA_GENERATION_STATUS_ACTIVE"}:
        local_state = "pending"
    else:
        local_state = "generated_not_stored"

    return MediaCheck(
        media_id=media_id,
        profile_name=asset.profile_name,
        project_id=project_id,
        state=state,
        flow_status=flow_status,
        workflow_id=workflow_id,
        failure_message=failure_message,
        local_state=local_state,
        catalog_status=asset.status,
        local_files=existing_files,
    )


def record_local_file(asset: AssetLookup, path: Path, size: int) -> None:
    """Write the ``local_files`` row for a recovered asset.

    Without this the file is on disk and the catalog still reports ``copy_count: 0``,
    which is the state that made the orphan invisible in the first place.
    """
    settings = get_settings()
    with DataStore.open(settings.resolved_db_path()) as store:
        repo = DataRepository(store)
        repo.upsert_local_file(
            LocalFileRecord(
                id=str(uuid.uuid4()),
                profile_name=asset.profile_name,
                asset_id=asset.id,
                path=path,
                media_type="video/mp4",
                bytes=size,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        )
        if asset.status in {"pending", "MEDIA_GENERATION_STATUS_ACTIVE"}:
            repo.update_asset_status(
                asset.profile_name,
                asset.flow_media_id,
                "MEDIA_GENERATION_STATUS_SUCCESSFUL",
            )
        operation = repo.get_operation_for_output_asset(
            asset.profile_name, asset.flow_media_id, None
        )
        if operation is None or operation.status is not OperationStatus.STARTED:
            return
        unfinished = store.conn.execute(
            """
            SELECT 1
            FROM operation_assets oa
            JOIN assets a ON a.id = oa.asset_id
            WHERE oa.operation_id = ? AND oa.role = 'output'
              AND a.status != 'MEDIA_GENERATION_STATUS_SUCCESSFUL'
            LIMIT 1
            """,
            (operation.id,),
        ).fetchone()
        if unfinished is None:
            repo.update_operation_status(
                operation.id,
                OperationStatus.SUCCEEDED,
                datetime.now(UTC).isoformat(),
                None,
                None,
            )


async def download_media(
    *,
    media_id: str,
    profile: str | None,
    out_dir: Path | None,
) -> DownloadedMedia:
    """Recover *media_id* to disk and record it in the catalog.

    Raises :class:`DataStoreError` when the catalog has no row for *media_id* (or the id
    is ambiguous across profiles), and the transport's own typed errors when Flow does
    not serve the asset.
    """
    from gflow_cli.api.client import FlowApiClient  # noqa: PLC0415 - import cycle
    from gflow_cli.api.transports.migrated_recover import recover_clip  # noqa: PLC0415

    asset = resolve_asset(media_id, profile=profile, route=_ROUTE)
    project_id = _require_video_project(asset, route=_ROUTE, command="gflow data download")

    settings = get_settings()
    target_dir = out_dir or settings.output_dir
    profile_dir = _session_dir(asset.profile_name)

    with free_read():  # the clip was billed when it was generated; this fetch is free
        async with FlowApiClient(profile_dir=profile_dir) as client:
            clip = await recover_clip(
                client.page,
                project_id=project_id,
                media_id=media_id,
                out_dir=target_dir,
            )

    record_local_file(asset, clip.path, clip.bytes)
    log.info(
        "data.download.recovered",
        media_id=media_id,
        profile=asset.profile_name,
        path=str(clip.path),
        bytes=clip.bytes,
    )
    return DownloadedMedia(
        media_id=media_id,
        workflow_id=clip.workflow_id,
        profile_name=asset.profile_name,
        project_id=project_id,
        path=clip.path,
        bytes=clip.bytes,
    )
