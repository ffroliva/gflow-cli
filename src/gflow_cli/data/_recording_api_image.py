"""``OperationRecorder`` part: images generated through the Gemini API.

No Flow project exists for these rows, and each image is written as it arrives, so
a failure on a later one keeps the earlier ones in the catalog.
"""

# pyright: reportPrivateUsage=false
# The shared helpers are private to the data package; this module is one of its parts.

from __future__ import annotations

import mimetypes
from typing import TYPE_CHECKING

from gflow_cli.data._recorder_core import (
    RecorderCore,
    _classify_failure,
    _file_bytes,
    _file_sha256,
    _new_id,
    _now_utc_iso,
)
from gflow_cli.data.models import (
    AssetKind,
    AssetRecord,
    LocalFileRecord,
    OperationAssetRole,
    OperationKind,
    OperationRecord,
    OperationStatus,
)
from gflow_cli.data.redaction import redact_metadata
from gflow_cli.errors import GFlowError
from gflow_cli.redaction import redact_prompt, redact_sensitive_text
from gflow_cli.services.image_ports import GEMINI_PROFILE

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from gflow_cli.api.dto import GeneratedImage
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.storage import CloudStorageInfo


class ApiImageRecordingMixin(RecorderCore):
    """Records images generated through the Gemini API."""

    def start_api_image(
        self,
        *,
        profile_dir: Path,
        command: str,
        mode: OperationKind,
        request: GenerateImageRequest,
        input_asset_ids: Sequence[str] = (),
    ) -> str:
        """Insert the STARTED operation and return its id.

        ``input_asset_ids`` are catalog ids (``assets.id``), from any profile.
        """
        repo = self.repository
        profile_name = profile_dir.name.removeprefix("profile_")
        repo.upsert_profile(profile_name, profile_dir)

        pf, expanded_prompt = self._resolve_prompts(request)
        op_id = _new_id()
        repo.insert_operation(
            OperationRecord(
                id=op_id,
                profile_name=profile_name,
                flow_project_id=None,
                command=command,
                mode=mode,
                status=OperationStatus.STARTED,
                flow_operation_id=None,
                flow_batch_id=None,
                prompt=pf.prompt,
                prompt_hash=pf.prompt_hash,
                prompt_redacted=pf.prompt_redacted,
                model=request.model.value,
                aspect_ratio=request.aspect.value,
                error_type=None,
                error_detail=None,
                expanded_prompt=expanded_prompt,
            ),
        )
        try:
            metadata = self._generation_metadata(request)
            if metadata:
                repo.set_operation_metadata(op_id, metadata)
            for i, asset_id in enumerate(input_asset_ids):
                repo.link_operation_asset(op_id, asset_id, OperationAssetRole.INPUT, i)
        except BaseException as exc:
            # The caller never gets op_id, so nobody else can close the row.
            if isinstance(exc, GFlowError) and exc.detail:
                exc.detail = redact_sensitive_text(redact_prompt(exc.detail, request.prompt))
            self.finish_api_image(op_id=op_id, error=exc)
            raise
        return op_id

    def add_api_image(
        self,
        *,
        op_id: str,
        image: GeneratedImage,
        saved_path: Path | None,
        position: int,
        interaction_id: str | None,
        stored: bool,
        usage: Mapping[str, int],
        cloud_info: CloudStorageInfo | None = None,
    ) -> None:
        repo = self.repository
        profile_name = GEMINI_PROFILE
        asset_id = _new_id()
        width, height = image.dimensions
        repo.upsert_asset(
            AssetRecord(
                id=asset_id,
                profile_name=profile_name,
                flow_project_id=None,
                flow_media_id=image.media_name,
                flow_workflow_id=None,
                flow_media_generation_id=None,
                kind=AssetKind.IMAGE,
                status="ready",
                model=image.model_name_type,
                aspect_ratio=image.aspect_ratio,
                width=width,
                height=height,
                duration_seconds=None,
                seed=image.seed,
                metadata_json=redact_metadata(
                    {
                        "provider": "gemini",
                        "interaction_id": interaction_id,
                        "stored": stored,
                        "usage": dict(usage),
                    }
                ),
            ),
        )
        repo.link_operation_asset(op_id, asset_id, OperationAssetRole.OUTPUT, position)
        if cloud_info is not None or saved_path is not None:
            uri = cloud_info.uri if cloud_info is not None else ""
            file_name = saved_path.name if saved_path is not None else uri.rsplit("/", 1)[-1]
            local_only = saved_path if cloud_info is None else None
            repo.upsert_local_file(
                LocalFileRecord(
                    id=_new_id(),
                    profile_name=profile_name,
                    asset_id=asset_id,
                    path=local_only.resolve() if local_only is not None else None,
                    # The name, not str(): for a cloud path str() is the full URI.
                    media_type=mimetypes.guess_type(file_name)[0],
                    bytes=_file_bytes(local_only) if local_only is not None else None,
                    sha256=_file_sha256(local_only) if local_only is not None else None,
                    storage_provider=cloud_info.provider if cloud_info is not None else None,
                    cloud_uri=cloud_info.uri if cloud_info is not None else None,
                ),
            )

    def finish_api_image(self, *, op_id: str, error: BaseException | None) -> None:
        """Close the operation: SUCCEEDED, or FAILED with ``error`` classified."""
        status = OperationStatus.SUCCEEDED
        error_type = error_detail = None
        if error is not None:
            status = OperationStatus.FAILED
            error_type, error_detail = _classify_failure(error, mode=self.prompt_mode)
        self.repository.update_operation_status(
            op_id, status, _now_utc_iso(), error_type, error_detail
        )
