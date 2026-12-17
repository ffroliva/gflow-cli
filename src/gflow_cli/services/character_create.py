"""Saga: create a Flow Character (persist-before-spend, crash-recoverable).

The saga owns the 4-step character creation transaction:

  1. Entity creation  (free REST)
  2. Persist STARTED  (persist-before-spend gate)
  3. Face generation  (credit)
  4. Body generation  (credit, optional)
  5. PATCH entity     (free REST)
  6. Persist SUCCEEDED

If a crash occurs anywhere after step 2, the STARTED row in the database
contains the entity_id and any workflow/media ids already recorded.  On the
next invocation, :func:`character_create` detects the incomplete row, reuses
the entity_id, and skips any generation steps whose ids are already recorded.

A failure with NO slot committed is the one case that cannot be resumed: the
row's key is (project_id, name), so a retry under a different name never finds
it.  That case rolls the free entity back and flips the row to FAILED, instead
of leaving an ``Untitled Character  refs=0`` behind on every failed attempt.

Scenario coverage (mirrors the plan's test-scenario numbering):
  #3  recovery – resume finds entity_id, skips create_entity
  #4  recovery – resume skips already-recorded face slot
  #5  WireFormatError (parentEntityId mismatch) → record FAILED, re-raise
  #22 face then body are SEQUENTIAL (never gathered/parallelised)
"""

from __future__ import annotations

import contextlib
import dataclasses
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

import structlog

from gflow_cli.api.character import CharacterCreateResult, CharacterImageRequest
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.model_catalog import warn_if_retiring
from gflow_cli.display_names import check_name
from gflow_cli.errors import DataStoreError
from gflow_cli.services.model_catalog import resolve_local_catalog
from gflow_cli.storage import is_cloud_path

if TYPE_CHECKING:
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.transports.migrated_character import CreatedCharacter
    from gflow_cli.data.recorder import OperationRecorder

log = structlog.get_logger(__name__)
_ObjectList = list[object]
_StrDict = dict[str, str]


async def _commit_slot(
    client: FlowApiClient,
    *,
    project_id: str,
    slot: str,
    workflow_id: str,
    media_id: str,
    warnings: list[dict[str, str]],
    local_path: str | Path | None,
) -> None:
    """Commit a slot's media id, or report it unread / download-missing (#1811, #1938).

    An empty id is never PATCHed: it would clear the ``primaryMediaId`` Flow
    already gave the workflow. The workflow stays bound to the character; only
    gflow's copy of its media id (and the local file) is missing.
    """
    if media_id:
        await client.commit_workflow(workflow_id, project_id=project_id, primary_media_id=media_id)  # type: ignore[attr-defined]
        if local_path is None:
            log.warning("character_create.image_download_failed", slot=slot, media_id=media_id)
            warnings.append(_image_download_failed(slot, media_id))
        return
    log.warning("character_create.media_id_unread", slot=slot, workflow_id=workflow_id)
    warnings.append(_media_unread(slot, workflow_id))


_SLOTS = ("face", "body")


def _image_download_failed(slot: str, media_id: str) -> dict[str, str]:
    return {
        "type": "character_image_download_failed",
        "slot": slot,
        "media_id": media_id,
        "message": (
            f"the {slot} image ({media_id}) was bound to the character in Flow, but "
            "no local copy is available; open the character in Flow to view or save the image."
        ),
    }


def _media_unread(slot: str, workflow_id: str) -> dict[str, str]:
    return {
        "type": "character_media_unread",
        "slot": slot,
        "workflow_id": workflow_id,
        "message": (
            f"the {slot} image is bound to the character in Flow, but gflow could not "
            "read its media id, so it has no local copy from gflow."
        ),
    }


def _persisted_slot_ref(raw: str) -> str:
    return raw if is_cloud_path(raw) else str(Path(raw).resolve())


def _local_copy_missing(saved: str) -> bool:
    if is_cloud_path(saved):
        return False
    try:
        return not Path(saved).is_file()
    except OSError:  # e.g. PermissionError: warn, never block the resume
        return True


def _prior_slot_warnings(
    prior: dict[str, object] | None,
    *,
    prior_wf_ids: list[str],
    prior_media_ids: list[str],
) -> list[dict[str, str]]:
    """Rebuild unread-media or missing-download warnings for resumed slots (#1811, #1938)."""
    if prior is None:
        return []
    prior_missing = cast("list[str]", prior.get("download_failed_slots") or [])
    prior_paths = cast(_StrDict, prior.get("slot_paths") or {})
    warnings: list[dict[str, str]] = []
    for slot, wf, media in zip(_SLOTS, prior_wf_ids, prior_media_ids, strict=False):
        if not media:
            warnings.append(_media_unread(slot, wf))
            continue
        saved = prior_paths.get(slot)
        if slot in prior_missing or (saved is not None and _local_copy_missing(saved)):
            warnings.append(_image_download_failed(slot, media))
    return warnings


def _prior_image_paths(
    prior: dict[str, object] | None, *, prior_wf_ids: list[str]
) -> list[str | None]:
    """The local path each recorded slot saved, so a retry registers its file too (#2111)."""
    saved = cast(_StrDict, (prior or {}).get("slot_paths") or {})
    refs = [saved.get(slot) for slot, _ in zip(_SLOTS, prior_wf_ids, strict=False)]
    # A cloud ref or a file that is gone has no local copy to register (the resume warns).
    return [
        ref if ref is not None and not is_cloud_path(ref) and not _local_copy_missing(ref) else None
        for ref in refs
    ]


def _prior_download_state(
    prior: dict[str, object] | None,
) -> tuple[int, list[str], dict[str, str]]:
    """Slots already recorded, and their failed / saved downloads, from a resumed row."""
    if not prior:
        return 0, [], {}
    return (
        len(cast("_ObjectList", prior.get("workflow_ids") or [])),
        list(cast("list[str]", prior.get("download_failed_slots") or [])),
        dict(cast(_StrDict, prior.get("slot_paths") or {})),
    )


def _record_partial_with_download_status(
    recorder: OperationRecorder,
    *,
    row_id: str,
    workflow_ids: list[str],
    primary_media_ids: list[str],
    image_paths: list[str | None],
    prior: dict[str, object] | None = None,
    face: CharacterImageRequest | None = None,
    body: CharacterImageRequest | None = None,
) -> None:
    if not workflow_ids:
        recorder.record_character_partial(
            row_id=row_id,
            workflow_ids=workflow_ids,
            primary_media_ids=primary_media_ids,
        )
        return
    prior_count, failed, slot_paths = _prior_download_state(prior)
    for idx, (media, path) in enumerate(zip(primary_media_ids, image_paths, strict=False)):
        if idx < prior_count or idx >= len(_SLOTS) or not media:
            continue
        slot = _SLOTS[idx]
        if path is not None:
            slot_paths[slot] = _persisted_slot_ref(str(path))
        elif slot not in failed:
            failed.append(slot)
    slot_models = (
        _resolved_slot_models(prior, slot_count=len(workflow_ids), face=face, body=body)
        if face is not None
        else None
    )
    slot_timestamps = _partial_slot_timestamps(prior, slot_count=len(workflow_ids))
    recorder.record_character_partial(
        row_id=row_id,
        workflow_ids=workflow_ids,
        primary_media_ids=primary_media_ids,
        download_failed_slots=failed or None,
        slot_paths=slot_paths or None,
        slot_models=slot_models,
        slot_timestamps=slot_timestamps,
    )


def _log_character_create_failure(exc: Exception, entity_id: str) -> None:
    log.error(
        "character_create.failed",
        entity_id=entity_id,
        error=str(exc),
        exc_info=True,
    )


async def _entity_has_bound_work(client: FlowApiClient, project_id: str, entity_id: str) -> bool:
    """Does the BACKEND think this entity has a generated reference bound to it?

    Guards the rollback below. Errs on the side of keeping the entity: an
    unreadable backend returns ``True``, because deleting real work is worse
    than leaving an orphan the user can remove with ``gflow character rm``.
    """
    try:
        character = await client.get_character(project_id, entity_id=entity_id)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - unreadable means "do not delete"
        log.warning(
            "character_create.rollback_check_failed",
            entity_id=entity_id,
            exc_info=True,
        )
        return True
    return bool(
        getattr(character, "workflow_ids", ()) or getattr(character, "thumbnail_media_id", None)
    )


async def _rollback_if_unbilled(
    client: FlowApiClient,
    recorder: OperationRecorder,
    *,
    project_id: str,
    entity_id: str,
    row_id: str,
    exc: Exception,
    workflow_ids: list[str],
    generated_new: bool,
) -> None:
    if generated_new or workflow_ids or await _entity_has_bound_work(client, project_id, entity_id):
        return
    try:
        await client.delete_characters(project_id, [entity_id])  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — rollback is advisory, never fatal
        log.warning(
            "character_create.orphan_rollback_failed",
            entity_id=entity_id,
            project_id=project_id,
            exc_info=True,
        )
    else:
        log.info(
            "character_create.orphan_rolled_back",
            entity_id=entity_id,
            project_id=project_id,
        )
    recorder.record_character_abandoned(row_id=row_id, exc=exc)


def _canonical_image_model(model: str | None) -> str | None:
    """Map a CLI/request image model alias to the wire enum value stored in the catalog."""
    if model is None:
        return None
    try:
        return ImageModel.from_cli(model).value
    except ValueError:
        return model


def _resolved_slot_models(
    prior: dict[str, object] | None,
    *,
    slot_count: int,
    face: CharacterImageRequest,
    body: CharacterImageRequest | None,
) -> list[str | None]:
    """Preserve recorded models on resumed slots; apply the request model only to new ones."""
    prior_wfs = cast("_ObjectList", prior.get("workflow_ids") or []) if prior else []
    prior_models = list(cast("list[str | None]", prior.get("slot_models") or [])) if prior else []
    requested: list[str | None] = [_canonical_image_model(face.model)]
    if body is not None:
        requested.append(_canonical_image_model(body.model))
    models: list[str | None] = []
    for idx in range(slot_count):
        if idx < len(prior_models):
            models.append(prior_models[idx])
        elif idx < len(prior_wfs):
            models.append(None)
        elif idx < len(requested):
            models.append(requested[idx])
        else:
            models.append(None)
    return models


def _partial_slot_timestamps(
    prior: dict[str, object] | None, *, slot_count: int
) -> list[str | None]:
    """Stamp only the newly finished slot; keep resumed slots' persisted timestamps."""
    prior_count = len(cast("_ObjectList", prior.get("workflow_ids") or [])) if prior else 0
    prior_ts = list(cast("list[str | None]", prior.get("slot_timestamps") or [])) if prior else []
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    out: list[str | None] = []
    for idx in range(slot_count):
        if idx < prior_count:
            out.append(prior_ts[idx] if idx < len(prior_ts) else None)
        elif idx == slot_count - 1:
            out.append(now)
        else:
            out.append(None)
    return out


def _warn_retiring_models(profile_dir: Path, *requests: CharacterImageRequest | None) -> None:
    """#2048: one warning per distinct model; an unknown alias is the picker's to refuse."""
    models: dict[ImageModel, None] = {}
    for request in requests:
        if request is not None:
            with contextlib.suppress(ValueError):
                models[ImageModel.from_cli(request.model)] = None
    if models:
        resolution = resolve_local_catalog(profile_dir)
        for model in models:
            warn_if_retiring(model, today=date.today(), resolution=resolution)


async def character_create(
    client: FlowApiClient,
    recorder: OperationRecorder,
    *,
    profile_name: str,
    profile_dir: Path,
    project_id: str,
    name: str,
    face: CharacterImageRequest,
    body: CharacterImageRequest | None = None,
    voice: str | None = None,
    personality: str | None = None,
    locale: str | None = None,
    format_prompt: bool = False,
) -> CharacterCreateResult:
    """Orchestrate the persist-before-spend character creation saga.

    Parameters
    ----------
    client:
        A :class:`~gflow_cli.api.client.FlowApiClient` instance.
    recorder:
        An :class:`~gflow_cli.data.recorder.OperationRecorder` instance.
    profile_name:
        Name of the active gflow profile (forwarded to the recorder).
    profile_dir:
        Filesystem path of the active profile directory.
    project_id:
        The Flow project id to create the character in.
    name:
        Display name for the new character.
    face:
        Image-generation parameters for the face reference slot (slot 0).
    body:
        Image-generation parameters for the body reference slot (slot 1).
        ``None`` means a face-only character.
    voice:
        Optional preset voice id.
    personality:
        Optional personality notes (may be redacted by the recorder).
    locale:
        BCP-47 locale forwarded to ``generate_character_image``. ``None``
        (the default) means "use the ACCOUNT's own locale", resolved live
        from Flow — see #580. A hardcoded default silently routed every
        non-``en`` account to the wrong editor URL.
    format_prompt:
        Whether to click Flow's prompt-format button before submitting, which
        rewrites the prompt into Flow's character prompt-engineering shape.

    Returns
    -------
    CharacterCreateResult
    """
    name = check_name(name, field="name")
    _warn_retiring_models(profile_dir, face, body)
    repo = recorder.repository

    # ------------------------------------------------------------------
    # Step 1: resume check — find an incomplete prior attempt
    # ------------------------------------------------------------------
    prior = repo.find_incomplete_character(project_id, name)

    if prior is not None:
        entity_id: str = cast(str, prior["entity_id"])
        row_id: str = cast(str, prior["row_id"])
        prior_wf_ids: list[str] = cast(list[str], prior["workflow_ids"])
        prior_media_ids: list[str] = cast(list[str], prior["primary_media_ids"])
        log.info(
            "character_create.resuming",
            project_id=project_id,
            name=name,
            entity_id=entity_id,
            prior_workflow_count=len(prior_wf_ids),
        )
    else:
        # ------------------------------------------------------------------
        # Step 2: create entity
        # ------------------------------------------------------------------
        entity_id = await client.create_entity(project_id)  # type: ignore[attr-defined]
        log.info(
            "character_create.entity_created",
            project_id=project_id,
            entity_id=entity_id,
        )

        # ------------------------------------------------------------------
        # Step 3: persist STARTED (persist-before-spend gate)
        # ------------------------------------------------------------------
        row_id = recorder.record_character_started(
            profile_name=profile_name,
            profile_dir=profile_dir,
            project_id=project_id,
            entity_id=entity_id,
            name=name,
            model=_canonical_image_model(face.model),
        )
        prior_wf_ids = []
        prior_media_ids = []
        log.info(
            "character_create.started_recorded",
            row_id=row_id,
            entity_id=entity_id,
        )
        log.info(
            "character.create_started",
            project_id=project_id,
            entity_id=entity_id,
        )

    # Mutable working lists (extended as each slot completes)
    workflow_ids: list[str] = list(prior_wf_ids)
    media_ids: list[str] = list(prior_media_ids)
    # Local on-disk path of each downloaded reference image, in slot order.
    # Slots reused from a recovered run keep the path the prior run saved (None when it
    # saved none): we do NOT re-generate/re-download them, but completion still registers
    # their files.
    image_paths: list[str | None] = _prior_image_paths(prior, prior_wf_ids=prior_wf_ids)
    generated_new = False
    warnings = _prior_slot_warnings(
        prior,
        prior_wf_ids=prior_wf_ids,
        prior_media_ids=prior_media_ids,
    )

    try:
        # ------------------------------------------------------------------
        # Step 4: face generation (slot 0) — skip if already recorded
        # ------------------------------------------------------------------
        face_done = len(workflow_ids) >= 1
        if not face_done:
            _face_result = cast(
                tuple[str, str, "str | Path | None"],
                await client.generate_character_image(  # type: ignore[attr-defined]
                    project_id=project_id,
                    entity_id=entity_id,
                    req=face,
                    image_reference_index=0,
                    locale=locale,
                    format_prompt=format_prompt,
                ),
            )
            generated_new = True
            wf0: str = _face_result[0]
            m0: str = _face_result[1]
            p0 = _face_result[2]
            await _commit_slot(
                client,
                project_id=project_id,
                slot="face",
                workflow_id=wf0,
                media_id=m0,
                warnings=warnings,
                local_path=p0,
            )
            workflow_ids.append(wf0)
            media_ids.append(m0)
            image_paths.append(str(p0) if p0 is not None else None)
            # Persist partial state immediately (crash-safe before body)
            _record_partial_with_download_status(
                recorder,
                row_id=row_id,
                workflow_ids=list(workflow_ids),
                primary_media_ids=list(media_ids),
                image_paths=image_paths,
                prior=prior,
                face=face,
                body=body,
            )
            log.info(
                "character_create.face_done",
                workflow_id=wf0,
                media_id=m0,
            )
        else:
            log.info(
                "character_create.face_skipped_already_recorded",
                workflow_id=workflow_ids[0],
            )

        # ------------------------------------------------------------------
        # Step 5: body generation (slot 1) — sequential, only if requested
        # ------------------------------------------------------------------
        if body is not None:
            body_done = len(workflow_ids) >= 2
            if not body_done:
                # Inject face_media_id into the body request (scenario #22 sequencing)
                face_media_id = media_ids[0]
                body_req = dataclasses.replace(
                    body,
                    image_reference_index=1,
                    face_media_id=face_media_id,
                )
                _body_result = cast(
                    tuple[str, str, "str | Path | None"],
                    await client.generate_character_image(  # type: ignore[attr-defined]
                        project_id=project_id,
                        entity_id=entity_id,
                        req=body_req,
                        image_reference_index=1,
                        locale=locale,
                        format_prompt=format_prompt,
                    ),
                )
                generated_new = True
                wf1: str = _body_result[0]
                m1: str = _body_result[1]
                p1 = _body_result[2]
                await _commit_slot(
                    client,
                    project_id=project_id,
                    slot="body",
                    workflow_id=wf1,
                    media_id=m1,
                    warnings=warnings,
                    local_path=p1,
                )
                workflow_ids.append(wf1)
                media_ids.append(m1)
                image_paths.append(str(p1) if p1 is not None else None)
                # Persist again with both slots
                _record_partial_with_download_status(
                    recorder,
                    row_id=row_id,
                    workflow_ids=list(workflow_ids),
                    primary_media_ids=list(media_ids),
                    image_paths=image_paths,
                    prior=prior,
                    face=face,
                    body=body,
                )
                log.info(
                    "character_create.body_done",
                    workflow_id=wf1,
                    media_id=m1,
                )
            else:
                log.info(
                    "character_create.body_skipped_already_recorded",
                    workflow_id=workflow_ids[1],
                )

        # ------------------------------------------------------------------
        # Step 6: PATCH entity (free REST — sets display_name + workflow_ids)
        # ------------------------------------------------------------------
        await client.patch_entity(  # type: ignore[attr-defined]
            project_id=project_id,
            entity_id=entity_id,
            display_name=name,
            workflow_ids=workflow_ids,
            voice=voice,
            personality=personality,
        )
        log.info(
            "character_create.entity_patched",
            entity_id=entity_id,
            workflow_count=len(workflow_ids),
        )

        # ------------------------------------------------------------------
        # Step 7: record SUCCEEDED
        # ------------------------------------------------------------------
        slot_models = _resolved_slot_models(
            prior, slot_count=len(workflow_ids), face=face, body=body
        )
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=workflow_ids,
            primary_media_ids=media_ids,
            voice=voice,
            personality=personality,
            image_paths=image_paths,
            # The face slot's model: kept on resume, unknown for a pre-fix slot.
            model=next(iter(slot_models), None),
            slot_models=slot_models,
        )
        log.info("character_create.completed", entity_id=entity_id, name=name)
        log.info(
            "character.create_completed",
            entity_id=entity_id,
            workflow_count=len(workflow_ids),
        )

    except Exception as exc:
        # Record FAILED while preserving any partial workflow/media ids already
        # accumulated.  The row is kept intact so the next invocation can
        # detect the STARTED row via find_incomplete_character and resume.
        # NOTE: find_incomplete_character queries for status='started', so we
        # do NOT flip to FAILED here — the row stays STARTED for recoverability.
        # We DO record the partial data though.
        _record_partial_with_download_status(
            recorder,
            row_id=row_id,
            workflow_ids=list(workflow_ids),
            primary_media_ids=list(media_ids),
            image_paths=image_paths,
            prior=prior,
            face=face,
            body=body,
        )
        await _rollback_if_unbilled(
            client,
            recorder,
            project_id=project_id,
            entity_id=entity_id,
            row_id=row_id,
            exc=exc,
            workflow_ids=workflow_ids,
            generated_new=generated_new,
        )
        _log_character_create_failure(exc, entity_id)
        raise

    return CharacterCreateResult(
        entity_id=entity_id,
        project_id=project_id,
        workflow_ids=tuple(workflow_ids),
        primary_media_ids=tuple(media_ids),
        name=name,
        voice=voice,
        image_paths=tuple(image_paths),
        generated_new=generated_new,
        warnings=tuple(warnings),
    )


async def _read_editor_thumbnail(
    client: FlowApiClient,
    project_id: str,
    entity_id: str,
) -> str | None:
    try:
        char = await client.get_character(project_id, entity_id=entity_id)  # type: ignore[attr-defined]
        raw_thumb = getattr(char, "thumbnail_media_id", None)
        if isinstance(raw_thumb, str) and raw_thumb:
            return raw_thumb
    except Exception:  # noqa: BLE001 - best-effort repair never drops the created character
        log.warning(
            "character_create.editor_entity_repair_failed",
            entity_id=entity_id,
            exc_info=True,
        )
    return None


async def _read_editor_slot_media(
    client: FlowApiClient,
    project_id: str,
    entity_id: str,
    wf_id: str,
) -> str | None:
    try:
        found = await client.workflow_primary_media_id(project_id, wf_id, wait=True)
        if isinstance(found, str) and found:
            return found
    except Exception:  # noqa: BLE001 - best-effort repair never drops the created entity
        log.warning(
            "character_create.editor_workflow_repair_failed",
            entity_id=entity_id,
            workflow_id=wf_id,
            exc_info=True,
        )
    return None


async def _repair_editor_media_ids(
    client: FlowApiClient,
    project_id: str,
    created: CreatedCharacter,
) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    """Fill missing slot media ids from the entity thumbnail / ``Zzl0ze`` listing (#1938)."""
    wfs = created.workflow_ids
    if len(created.media_ids) == len(wfs) and all(created.media_ids):
        return created.media_ids, []

    repaired = [created.media_ids[i] if i < len(created.media_ids) else "" for i in range(len(wfs))]
    warnings: list[dict[str, str]] = []
    if not any(not mid for mid in repaired):
        return tuple(repaired), warnings

    thumb = (
        await _read_editor_thumbnail(client, project_id, created.entity_id)
        if not repaired[0]
        else None
    )
    for idx, wf_id in enumerate(wfs):
        if repaired[idx]:
            continue
        if idx == 0 and thumb:
            repaired[idx] = thumb
            continue
        if found := await _read_editor_slot_media(client, project_id, created.entity_id, wf_id):
            repaired[idx] = found
            continue
        slot = _SLOTS[idx] if idx < len(_SLOTS) else f"slot_{idx}"
        log.warning("character_create.media_id_unread", slot=slot, workflow_id=wf_id)
        warnings.append(_media_unread(slot, wf_id))
    return tuple(repaired), warnings


def _editor_slot_models(created: CreatedCharacter) -> list[str | None] | None:
    return list(created.models) if created.models else None


def _editor_operation_model(created: CreatedCharacter) -> str | None:
    slots = len(created.workflow_ids)
    if slots == 0 or len(created.models) < slots:
        return None
    slot_models = created.models[:slots]
    return slot_models[0] if all(m is not None for m in slot_models) else None


async def _finish_editor_create(
    client: FlowApiClient,
    recorder: OperationRecorder,
    created: CreatedCharacter,
    *,
    source: str,
    profile_name: str,
    profile_dir: Path,
    project_id: str,
    name: str,
    voice: str | None,
    personality: str | None,
) -> CharacterCreateResult:
    """Persist the editor entity immediately, then repair any missing slot media ids (#1938)."""
    row_id = _persist_editor_create(
        recorder,
        created,
        source=source,
        profile_name=profile_name,
        profile_dir=profile_dir,
        project_id=project_id,
        name=name,
        voice=voice,
        personality=personality,
        media_ids=created.media_ids,
    )
    media_ids, warnings = await _repair_editor_media_ids(client, project_id, created)
    if row_id is not None and media_ids != created.media_ids:
        _update_editor_completed(
            recorder,
            row_id=row_id,
            created=created,
            media_ids=media_ids,
            voice=voice,
            personality=personality,
        )
    log.info(
        "character_create.editor_completed",
        source=source,
        entity_id=created.entity_id,
        workflow_count=len(created.workflow_ids),
    )
    return CharacterCreateResult(
        entity_id=created.entity_id,
        project_id=project_id,
        workflow_ids=created.workflow_ids,
        primary_media_ids=media_ids,
        name=name,
        voice=voice,
        image_paths=(),
        warnings=tuple(warnings),
    )


async def character_create_from_files(
    client: FlowApiClient,
    recorder: OperationRecorder,
    *,
    profile_name: str,
    profile_dir: Path,
    project_id: str,
    name: str,
    portrait: Path,
    body: Path | None = None,
    voice: str | None = None,
    personality: str | None = None,
) -> CharacterCreateResult:
    """Build a character from local images (flow.google.com, #639) and record it.

    No resume saga: nothing is generated and nothing is billed. A failure after the first
    upload is not retried: the error is ``retryable: false`` with ``next_action: reconcile``,
    because a re-run would create a second character; check ``character list`` first. The
    entity only exists once its first image does, so the operation is recorded
    immediately after the transport returns, with its id and name in one row. A failure
    after the create names the leftover entity in the error's remediation hint."""
    name = check_name(name, field="name")
    created = await client.create_character_from_files(
        project_id,
        name=name,
        portrait=portrait,
        body=body,
        voice=voice,
        personality=personality,
    )
    return await _finish_editor_create(
        client,
        recorder,
        created,
        source="files",
        profile_name=profile_name,
        profile_dir=profile_dir,
        project_id=project_id,
        name=name,
        voice=voice,
        personality=personality,
    )


async def character_create_from_prompts(
    client: FlowApiClient,
    recorder: OperationRecorder,
    *,
    profile_name: str,
    profile_dir: Path,
    project_id: str,
    name: str,
    face_prompt: str,
    body_prompt: str | None = None,
    voice: str | None = None,
    personality: str | None = None,
    format_prompt: bool = False,
    locale: str | None = None,
) -> CharacterCreateResult:
    """Generate a character from prompts on flow.google.com (#1587, #1908).

    Optional editor formatting and locale are forwarded unchanged to the migrated path.

    The character editor creates the entity with its portrait, so there is no resume saga:
    as with :func:`character_create_from_files`, a failure after the create names the
    entity and is not retryable, and the operation is recorded immediately once the
    transport returns."""
    name = check_name(name, field="name")
    created = await client.create_character_from_prompts(
        project_id,
        name=name,
        face_prompt=face_prompt,
        body_prompt=body_prompt,
        voice=voice,
        personality=personality,
        format_prompt=format_prompt,
        locale=locale,
    )
    return await _finish_editor_create(
        client,
        recorder,
        created,
        source="prompts",
        profile_name=profile_name,
        profile_dir=profile_dir,
        project_id=project_id,
        name=name,
        voice=voice,
        personality=personality,
    )


def _update_editor_completed(
    recorder: OperationRecorder,
    *,
    row_id: str,
    created: CreatedCharacter,
    media_ids: tuple[str, ...],
    voice: str | None,
    personality: str | None,
) -> None:
    try:
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=list(created.workflow_ids),
            primary_media_ids=list(media_ids),
            voice=voice,
            personality=personality,
            model=_editor_operation_model(created),
            slot_models=_editor_slot_models(created),
        )
    except DataStoreError as exc:
        log.warning(
            "data.persistence_failed_after_success",
            error_class=type(exc).__name__,
            detail=exc.detail,
            entity_id=created.entity_id,
        )


def _persist_editor_create(
    recorder: OperationRecorder,
    created: CreatedCharacter,
    *,
    source: str,
    profile_name: str,
    profile_dir: Path,
    project_id: str,
    name: str,
    voice: str | None,
    personality: str | None,
    media_ids: tuple[str, ...],
) -> str | None:
    """Record a character the editor already created, in one STARTED-then-COMPLETED pair."""
    row_id: str | None = None
    op_model = _editor_operation_model(created)
    slot_models = _editor_slot_models(created)
    try:
        row_id = recorder.record_character_started(
            profile_name=profile_name,
            profile_dir=profile_dir,
            project_id=project_id,
            entity_id=created.entity_id,
            name=name,
            source=source,
            model=op_model,
        )
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=list(created.workflow_ids),
            primary_media_ids=list(media_ids),
            voice=voice,
            personality=personality,
            model=op_model,
            slot_models=slot_models,
        )
    except DataStoreError as exc:
        # The character exists in Flow by now. Failing here would hide its id and invite a
        # re-run that creates a duplicate; the exit-16 contract is warn and continue.
        log.warning(
            "data.persistence_failed_after_success",
            error_class=type(exc).__name__,
            detail=exc.detail,
            entity_id=created.entity_id,
        )
        # Abandon a row left STARTED: only a labs-saga row (no source) is ever resumed, but
        # a finished character must not read as in progress.
        if row_id is not None:
            with contextlib.suppress(DataStoreError):
                recorder.record_character_abandoned(row_id=row_id, exc=exc)
        return None
    return row_id
