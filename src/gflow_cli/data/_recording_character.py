"""``OperationRecorder`` part: character creation (#1249 wave 2).

Moved out of ``recorder.py`` unchanged.
"""

# pyright: reportPrivateUsage=false
# The shared helpers are private to the data package; this module is one of its parts.

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import TYPE_CHECKING, cast

from gflow_cli.data.models import (
    AssetKind,
    AssetRecord,
    LocalFileRecord,
    OperationAssetRole,
    OperationKind,
    OperationRecord,
    OperationStatus,
    ProjectRecord,
)
from gflow_cli.data.redaction import (
    prompt_fields,
    redact_metadata,
)

if TYPE_CHECKING:
    from gflow_cli.data.repository import DataRepository

    # Both generation requests carry the tool-provenance fields the recorder reads.


from gflow_cli.data._recorder_core import (
    RecorderCore,
    _classify_failure,
    _file_bytes,
    _file_sha256,
    _new_id,
    _now_utc_iso,
)


def _opt_str_list(raw: object) -> list[str | None] | None:
    if not isinstance(raw, list):
        return None
    items = cast("list[object]", raw)
    return [v if isinstance(v, str) else None for v in items]


def _merge_slot_timestamps(
    existing_raw: object,
    incoming: list[str | None],
) -> list[str | None]:
    existing = _opt_str_list(existing_raw) or []
    merged: list[str | None] = []
    for idx, ts in enumerate(incoming):
        if idx < len(existing) and existing[idx] is not None:
            merged.append(existing[idx])
        elif ts is not None:
            merged.append(ts)
        else:
            merged.append(None)
    return merged


class CharacterRecordingMixin(RecorderCore):
    """Records character creation."""

    def record_character_started(
        self,
        *,
        profile_name: str,
        profile_dir: Path,
        project_id: str,
        entity_id: str,
        name: str,
        source: str | None = None,
        model: str | None = None,
    ) -> str:
        """Insert an OperationRecord(mode=CHARACTER, status=STARTED) BEFORE any
        credited generation.  Stores ``entity_id`` and ``name`` in the new
        ``metadata_json`` column so the row is recoverable after a crash.

        Returns the operation row ``id`` for later update via
        :meth:`record_character_completed`.
        """
        repo = self.repository

        repo.upsert_profile(profile_name, profile_dir)
        repo.upsert_project(
            ProjectRecord(
                id=_new_id(),
                profile_name=profile_name,
                flow_project_id=project_id,
                title=None,
                source="generated",
            ),
        )

        op_id = _new_id()
        repo.insert_operation(
            OperationRecord(
                id=op_id,
                profile_name=profile_name,
                flow_project_id=project_id,
                command="character create",
                mode=OperationKind.CHARACTER,
                status=OperationStatus.STARTED,
                flow_operation_id=entity_id,
                flow_batch_id=None,
                prompt=None,
                prompt_hash=None,
                prompt_redacted=False,
                model=model,
                aspect_ratio=None,
                error_type=None,
                error_detail=None,
            ),
        )
        # Write entity_id + name into metadata_json immediately so a crash
        # before record_character_completed still leaves a recoverable row.
        # A ``source`` ("files", "prompts") marks a create the flow.google.com editor made,
        # which never resumes: the labs saga's resume lookup skips such a row even if it is
        # left STARTED.
        meta: dict[str, object] = {"entity_id": entity_id, "name": name}
        if source is not None:
            meta["source"] = source
        repo.set_operation_metadata(op_id, meta)
        return op_id

    def record_character_partial(
        self,
        *,
        row_id: str,
        workflow_ids: list[str],
        primary_media_ids: list[str],
        download_failed_slots: list[str] | None = None,
        slot_paths: dict[str, str] | None = None,
        slot_models: list[str | None] | None = None,
        slot_timestamps: list[str | None] | None = None,
    ) -> None:
        """Merge newly-recorded workflow/media ids into a STARTED row.

        Called after each individual commit_workflow so that a crash between
        face-gen and body-gen leaves the row with the face ids already
        persisted — recovery can then skip the face slot.

        The row stays in STARTED status; only ``metadata_json`` is updated.
        """
        import json as _json

        repo = self.repository
        # Read current metadata, merge in new ids.
        row = repo.store.conn.execute(
            "SELECT metadata_json FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()
        meta: dict[str, object] = {}
        if row and row["metadata_json"]:
            try:
                meta = _json.loads(row["metadata_json"])
            except (ValueError, TypeError):
                meta = {}
        meta["workflow_ids"] = workflow_ids
        meta["primary_media_ids"] = primary_media_ids
        if download_failed_slots is not None:
            meta["download_failed_slots"] = download_failed_slots
        if slot_paths is not None:
            meta["slot_paths"] = slot_paths
        if slot_models is not None:
            meta["slot_models"] = slot_models
        if slot_timestamps is not None:
            meta["slot_timestamps"] = _merge_slot_timestamps(
                meta.get("slot_timestamps"), slot_timestamps
            )
        repo.set_operation_metadata(row_id, meta)

    def record_character_completed(
        self,
        *,
        row_id: str,
        workflow_ids: list[str],
        primary_media_ids: list[str],
        voice: str | None = None,
        personality: str | None = None,
        media_metadata: dict[str, object] | None = None,
        image_paths: list[str | None] | None = None,
        model: str | None = None,
        slot_models: list[str | None] | None = None,
        slot_timestamps: list[str | None] | None = None,
    ) -> None:
        """Update the STARTED row to SUCCEEDED.

        * ``personality`` is routed through
          :func:`~gflow_cli.data.redaction.prompt_fields` so that in
          ``prompt_mode="redacted"`` mode no plaintext is stored.
        * ``media_metadata`` is routed through
          :func:`~gflow_cli.data.redaction.redact_metadata` so that signed URLs
          (``signature=`` / ``Expires=`` / ``fifeUrl``) are never persisted.
        * ``image_paths`` is the LOCAL on-disk path of each downloaded reference
          image (slot order, parallel to ``primary_media_ids``).  Each non-None
          path is persisted as an asset + local-file row; when ``model`` is
          known for generated slots without local files (editor or download
          failure), asset rows are still recorded so ``data list images`` and
          ``data usage`` see them. Signed CDN URLs are never persisted (scenario #16).
        """
        repo = self.repository
        pf = prompt_fields(personality, mode=self.prompt_mode)

        # Collect safe metadata (workflow/media ids + optional redacted fields). The
        # write replaces the column, so the STARTED row's identity is carried over (#737).
        started = repo.get_operation_metadata(row_id)
        effective_slot_models = (
            slot_models if slot_models is not None else _opt_str_list(started.get("slot_models"))
        )
        effective_slot_timestamps = (
            slot_timestamps
            if slot_timestamps is not None
            else _opt_str_list(started.get("slot_timestamps"))
        )
        meta: dict[str, object] = {
            **{k: started[k] for k in ("entity_id", "name") if k in started},
            "workflow_ids": workflow_ids,
            "primary_media_ids": primary_media_ids,
        }
        if voice is not None:
            meta["voice"] = voice
        if media_metadata is not None:
            meta["media_metadata"] = redact_metadata(media_metadata)

        # Persist output assets before flipping the row to SUCCEEDED so an interrupted write
        # leaves the row STARTED (recoverable/abandonable) rather than SUCCEEDED with no assets.
        self._record_character_local_files(
            row_id=row_id,
            workflow_ids=workflow_ids,
            primary_media_ids=primary_media_ids,
            image_paths=image_paths or [],
            model=model,
            slot_models=effective_slot_models,
            slot_timestamps=effective_slot_timestamps,
        )
        repo.update_operation_metadata(
            row_id,
            status=OperationStatus.SUCCEEDED,
            completed_at=_now_utc_iso(),
            prompt=pf.prompt,
            prompt_hash=pf.prompt_hash,
            prompt_redacted=pf.prompt_redacted,
            metadata_json=meta,
            model=model,
        )

    def record_character_abandoned(self, *, row_id: str, exc: BaseException) -> None:
        """Flip a zero-progress character STARTED row to FAILED (#703).

        Only the saga's rollback path calls this: the run failed before the
        first slot committed, so the row records no workflow id and buys no
        resume.  Leaving it STARTED keeps ``find_incomplete_character``
        pointing at an entity the saga has just deleted.  Classification goes
        through the same ``_classify_failure`` taxonomy as every other FAILED
        row, so nothing parallel can drift.
        """
        error_type, error_detail = _classify_failure(exc, mode=self.prompt_mode)
        self.repository.update_operation_status(
            row_id, OperationStatus.FAILED, _now_utc_iso(), error_type, error_detail
        )

    def _record_character_local_files(
        self,
        *,
        row_id: str,
        workflow_ids: list[str],
        primary_media_ids: list[str],
        image_paths: list[str | None],
        model: str | None = None,
        slot_models: list[str | None] | None = None,
        slot_timestamps: list[str | None] | None = None,
    ) -> None:
        """Upsert asset rows (and local-file rows when downloaded) for character slots.

        Only local file paths are stored — never a signed CDN URL (scenario
        #16).  Slots without a local file are still recorded as assets when
        they hold a generated ``flow_media_id`` and non-None model (editor creates
        or failed downloads); file uploads without local paths or models are
        skipped.
        """
        repo = self.repository
        op_row = repo.store.conn.execute(
            "SELECT profile_name, flow_project_id, model FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()
        if op_row is None:
            return
        profile_name = op_row["profile_name"]
        project_id = op_row["flow_project_id"]
        default_model = model if model is not None else op_row["model"]
        if not image_paths and default_model is None and not any(slot_models or ()):
            return

        linked_positions = {
            int(r["position"])
            for r in repo.store.conn.execute(
                "SELECT position FROM operation_assets WHERE operation_id = ? AND role = ?",
                (row_id, OperationAssetRole.OUTPUT.value),
            ).fetchall()
        }
        slot_count = max(len(image_paths), len(primary_media_ids), len(workflow_ids))
        for slot in range(slot_count):
            self._record_character_result_slot(
                repo=repo,
                row_id=row_id,
                profile_name=profile_name,
                project_id=project_id,
                image_paths=image_paths,
                primary_media_ids=primary_media_ids,
                workflow_ids=workflow_ids,
                default_model=default_model,
                slot_models=slot_models,
                slot_timestamps=slot_timestamps,
                slot=slot,
                linked_positions=linked_positions,
            )

    def _record_character_result_slot(
        self,
        *,
        repo: DataRepository,
        row_id: str,
        profile_name: str,
        project_id: str,
        image_paths: list[str | None],
        primary_media_ids: list[str],
        workflow_ids: list[str],
        default_model: str | None,
        slot_models: list[str | None] | None,
        slot_timestamps: list[str | None] | None,
        slot: int,
        linked_positions: set[int],
    ) -> None:
        path_str = image_paths[slot] if slot < len(image_paths) else None
        media_id = primary_media_ids[slot] if slot < len(primary_media_ids) else ""
        workflow_id = workflow_ids[slot] if slot < len(workflow_ids) else None
        slot_model = (
            slot_models[slot]
            if slot_models is not None and slot < len(slot_models)
            else default_model
        )
        slot_ts = (
            slot_timestamps[slot]
            if slot_timestamps is not None and slot < len(slot_timestamps)
            else None
        )
        self._record_character_slot(
            repo=repo,
            row_id=row_id,
            profile_name=profile_name,
            project_id=project_id,
            media_id=media_id,
            workflow_id=workflow_id,
            path_str=path_str,
            model=slot_model,
            created_at=slot_ts,
            slot=slot,
            linked_positions=linked_positions,
        )

    @staticmethod
    def _record_character_slot(
        *,
        repo: DataRepository,
        row_id: str,
        profile_name: str,
        project_id: str | None,
        media_id: str,
        workflow_id: str | None,
        path_str: str | None,
        model: str | None,
        created_at: str | None,
        slot: int,
        linked_positions: set[int],
    ) -> None:
        if path_str is None and (not media_id or model is None):
            return
        # Reuse an existing asset for repeated media ids under the natural key.
        existing_asset = (
            repo.get_asset_by_flow_media_id(profile_name, media_id) if media_id else None
        )
        asset_id = existing_asset.id if existing_asset is not None else _new_id()
        asset_project_id = project_id if path_str is not None else None
        if asset_project_id is None and existing_asset is not None:
            asset_project_id = existing_asset.flow_project_id
        asset_project_id = asset_project_id or project_id
        repo.upsert_asset(
            AssetRecord(
                id=asset_id,
                profile_name=profile_name,
                flow_project_id=asset_project_id,
                flow_media_id=media_id,
                flow_workflow_id=workflow_id,
                flow_media_generation_id=None,
                kind=AssetKind.IMAGE,
                status="ready",
                model=model,
                aspect_ratio=None,
                width=None,
                height=None,
                duration_seconds=None,
                seed=None,
                # The sync writes captions and marks here; a re-record must not erase them.
                metadata_json=existing_asset.metadata_json if existing_asset is not None else {},
                created_at=created_at,
            ),
        )
        if slot not in linked_positions:
            repo.link_operation_asset(row_id, asset_id, OperationAssetRole.OUTPUT, slot)
            linked_positions.add(slot)
        if path_str is None:
            return
        path = Path(path_str)
        media_type = mimetypes.guess_type(path.name)[0] or "image/png"
        repo.upsert_local_file(
            LocalFileRecord(
                id=_new_id(),
                profile_name=profile_name,
                asset_id=asset_id,
                path=path.resolve(),
                media_type=media_type,
                bytes=_file_bytes(path),
                sha256=_file_sha256(path),
                storage_provider=None,
                cloud_uri=None,
            ),
        )
