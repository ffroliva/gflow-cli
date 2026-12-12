"""Put a finished video where ``--out-file`` asked and record it in the catalog.

Shared by the CLI commands and the queue worker.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from gflow_cli.errors import DataStoreError
from gflow_cli.paths import relocate_video_variants
from gflow_cli.storage import cloud_info_from_path

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from gflow_cli.api.video import VideoResult
    from gflow_cli.data.recorder import OperationRecorder


def _record_one_video(
    recorder: OperationRecorder,
    *,
    profile_name: str,
    profile_dir: Path,
    request: Any,
    item: VideoResult,
    resolve_cloud: Callable[[Path], Any],
    on_error: Callable[[DataStoreError, VideoResult], None],
) -> None:
    try:
        recorder.record_completed_video(
            profile_name=profile_name,
            _profile_dir=profile_dir,
            request=request,
            result=item,
            cloud_storage_info=(
                resolve_cloud(item.local_path) if item.local_path is not None else None
            ),
        )
    except DataStoreError as exc:
        on_error(exc, item)


def relocate_and_record_completed_video(
    recorder: OperationRecorder,
    *,
    profile_name: str,
    profile_dir: Path,
    request: Any,
    result: VideoResult,
    output_file: Path | None,
    on_error: Callable[[DataStoreError, VideoResult], None],
    cloud_info_fn: Callable[[Path], Any] | None = None,
    output_root: Path | None = None,
) -> VideoResult:
    """Relocate ``result.local_path`` (or variants) and persist completed catalog rows."""

    resolve_cloud = cloud_info_fn or cloud_info_from_path
    relocated: VideoResult = relocate_video_variants(result, output_file, output_root=output_root)
    for item in relocated.variants or (relocated,):
        _record_one_video(
            recorder,
            profile_name=profile_name,
            profile_dir=profile_dir,
            request=request,
            item=item,
            resolve_cloud=resolve_cloud,
            on_error=on_error,
        )
    return relocated
