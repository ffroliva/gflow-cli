"""Fetch an already-generated asset by media id and record it locally (#865, #871).

Joins three pieces that already exist: the catalog row an orphaned asset always has,
the per-clip recovery in :mod:`gflow_cli.api.transports.migrated_recover`, and the
``local_files`` write that stops ``gflow data list`` reporting ``copy_count: 0`` for a
file that is now on disk.

Spends no credits — the generation it retrieves has already been billed.
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import structlog

from gflow_cli.config import get_settings
from gflow_cli.data.models import (
    AssetKind,
    AssetLookup,
    LocalFileRecord,
    OperationKind,
    OperationRecord,
    OperationStatus,
)
from gflow_cli.data.queries import get_prompt_history
from gflow_cli.data.repository import DataRepository, verified_local_path
from gflow_cli.data.store import DataStore
from gflow_cli.errors import AuthMissingError, ConfigurationError, DataStoreError, free_read
from gflow_cli.services.image_ports import GEMINI_PROFILE

log = structlog.get_logger(__name__)

_ROUTE = "data.download"
_ROUTE_DATA_MEDIA = "data.media"

__all__ = [
    "MediaCheck",
    "_ROUTE_DATA_MEDIA",
    "check_media",
    "download_media",
    "resolve_asset",
]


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


def describe_media(*, media_id: str, profile: str | None, route: str) -> dict[str, Any]:
    """What the catalog knows about one media id, prompt history included. No Flow call.

    The JSON shape shared by ``gflow data media ID`` and ``gflow_show_media`` (#2237).
    """
    asset = resolve_asset(media_id, profile=profile, route=route)
    return {
        "media_id": asset.flow_media_id,
        "profile": asset.profile_name,
        "project_id": asset.flow_project_id,
        "kind": asset.kind.value,
        **get_prompt_history(
            db_path=get_settings().resolved_db_path(),
            profile_name=asset.profile_name,
            media_id=asset.flow_media_id,
        ),
        "local_files": [
            str(f.path) if f.path is not None else f.cloud_uri for f in asset.local_files
        ],
    }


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
    from gflow_cli.services.provider_media import refuse_provider_media

    refuse_provider_media([media_id], route=_ROUTE_DATA_MEDIA)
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


def _recovered_version_settles_operation(
    asset: AssetLookup,
    operation: OperationRecord,
    workflow_id: str | None,
) -> bool:
    """True when the version Flow served proves *operation* finished (#2066)."""
    if operation.mode is OperationKind.EDIT:
        # An in-place edit shares the source clip's media id; Flow serving an older
        # version of that clip does not prove the edit succeeded.
        expected = operation.flow_operation_id or asset.flow_workflow_id
        return bool(expected and workflow_id and workflow_id == expected)
    expected_versions = {v for v in (operation.flow_operation_id, asset.flow_workflow_id) if v}
    if not expected_versions or not workflow_id:
        return True
    return workflow_id in expected_versions


def record_local_file(
    asset: AssetLookup,
    path: Path,
    size: int,
    *,
    workflow_id: str | None = None,
) -> None:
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
            ),
            supersede_existing=True,
        )
        # Flow returned the whole clip, so it is finished whatever the catalog still says.
        repo.update_asset_status(
            asset.profile_name, asset.flow_media_id, "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        )
        operation = repo.get_operation_for_output_asset(
            asset.profile_name, asset.flow_media_id, None
        )
        # A video operation links one output, so this clip is all it was waiting for —
        # provided Flow served that operation's version, not an earlier one.
        if (
            operation is not None
            and operation.status is OperationStatus.STARTED
            and _recovered_version_settles_operation(asset, operation, workflow_id)
        ):
            repo.update_operation_status(
                operation.id, OperationStatus.SUCCEEDED, datetime.now(UTC).isoformat(), None, None
            )


def _record_copy(asset: AssetLookup, path: Path) -> None:
    """Catalog the copied image. A fault warns: the copy is already on disk."""
    try:
        with DataStore.open(get_settings().resolved_db_path()) as store:
            DataRepository(store).upsert_local_file(
                LocalFileRecord(
                    id=str(uuid.uuid4()),
                    profile_name=asset.profile_name,
                    asset_id=asset.id,
                    path=path,
                    media_type=mimetypes.guess_type(path.name)[0],
                    bytes=path.stat().st_size,
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                )
            )
    except Exception as exc:  # noqa: BLE001 - the catalog is secondary to the delivered copy
        log.warning("media.copy_not_recorded", error_class=type(exc).__name__, local_path=str(path))


def _is_same_file(candidate: Path, source: Path) -> bool:
    """True when *candidate* is the stored file itself: a symlink, junction or hard link to it."""
    try:
        return os.path.samefile(candidate, source)
    except (OSError, ValueError):
        return False


def _gemini_copy(asset: AssetLookup, media_id: str, out_dir: Path | None) -> DownloadedMedia:
    """A Gemini image exists only where it was saved; nothing is fetched or generated."""
    files = asset.local_files if asset.kind is AssetKind.IMAGE else ()
    path = next((p for f in files if (p := verified_local_path(f)) is not None), None)
    if path is None:
        uris = [f.cloud_uri for f in files if f.cloud_uri]
        where = f" It is stored at {', '.join(uris)}." if uris else ""
        raise ConfigurationError(
            detail=f"Gemini API media {media_id!r} has no verified local image to download.{where}",
            remediation_hint=(
                "Copy the image from that storage location."
                if uris
                else "Gemini API images exist only where they were saved; gflow cannot fetch "
                "them again."
            ),
            route=_ROUTE,
        )
    source_path = path
    try:
        source_resolved = source_path.resolve(strict=True)
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            target = out_dir / f"{media_id}{path.suffix}"
            # copy2 into a directory writes a child of it. A Windows junction is not a
            # symbolic link to is_symlink, so the destination is also compared resolved.
            written = target / path.name if target.is_dir() else target
            if _is_same_file(written, source_path):
                path = written
            elif (
                target.is_symlink()
                or written.is_symlink()
                or written.resolve() != out_dir.resolve() / written.relative_to(out_dir)
            ):
                raise ConfigurationError(
                    detail=f"{target.name} is or holds a link; the image was not copied.",
                    route=_ROUTE,
                    charged="no",
                    next_action="fix_input",
                )
            elif written.is_dir():
                # Never pass an unverified nested directory to shutil.copy2(), which would
                # descend another level without running link/containment guards.
                raise ConfigurationError(
                    detail=f"{written.name} is a directory; the image was not copied.",
                    route=_ROUTE,
                    charged="no",
                    next_action="fix_input",
                )
            else:
                path = Path(shutil.copy2(path, written))
        size = path.stat().st_size
    except OSError as exc:
        raise ConfigurationError(
            detail=f"The local Gemini image could not be read or copied ({type(exc).__name__}).",
            route=_ROUTE,
            charged="no",
            next_action="retry",
        ) from None
    if path.resolve() != source_resolved:
        _record_copy(asset, path)
    return DownloadedMedia(
        media_id=media_id,
        workflow_id="",
        profile_name=asset.profile_name,
        project_id="",
        path=path,
        bytes=size,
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
    asset = resolve_asset(media_id, profile=profile, route=_ROUTE)
    if asset.profile_name == GEMINI_PROFILE:
        return _gemini_copy(asset, media_id, out_dir)

    from gflow_cli.api.client import FlowApiClient  # noqa: PLC0415 - import cycle
    from gflow_cli.api.transports.migrated_recover import recover_clip  # noqa: PLC0415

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

    record_local_file(asset, clip.path, clip.bytes, workflow_id=clip.workflow_id)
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
