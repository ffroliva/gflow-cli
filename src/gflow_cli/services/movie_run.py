"""The `movie run` pipeline: characters, then one generation per scene, then fetches.

Moved out of ``cli_movie`` (#1459) so the MCP tool ``gflow_movie_run`` runs the same loop
as the CLI. ``cli_movie`` keeps parsing, the dry-run plan and the Click command.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import structlog
from rich.markup import escape
from rich.text import Text

from gflow_cli._cli_helpers import (
    ui_surface_visibility,
    video_client_visibility,
    video_route,
)
from gflow_cli.api._flow_workspace import require_labs_instructions
from gflow_cli.api.character import CharacterImageRequest
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.credit_cap import (
    CreditBudget,
    mark_prior_work_billed,
    merged_media_ids,
    preserve_credit_cap_partials,
)
from gflow_cli.api.dto import GenerationCheckpoint, GenerationCheckpointObserver
from gflow_cli.api.generation_route import Route
from gflow_cli.api.image import AgentInstruction, describe_result_warning
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports._common import recoverable_clip_hint
from gflow_cli.api.transports.migrated_recover import recover_clip
from gflow_cli.api.video import (
    Aspect,
    GenerateVideoRequest,
    Mode,
    VideoModel,
    VideoStarted,
    is_media_uuid,
    raise_if_video_failed,
)
from gflow_cli.composition import (
    Character,
    ManifestCard,
    Scene,
    SceneInstructions,
    build_handoff,
    compose_prompt,
    resume_hash,
)
from gflow_cli.config import Settings, get_settings
from gflow_cli.data.models import OperationKind
from gflow_cli.data.recorder import OperationRecorder, record_failed_operation_safe
from gflow_cli.errors import (
    IMAGE_OUTPUT_IP_FILTER_REASON,
    RETRY_ACTIONS,
    ConfigurationError,
    ContentPolicyError,
    CreditCapExceededError,
    DataStoreError,
    FlowApiError,
    FlowHostMigratedError,
    GFlowError,
    MediaDownloadError,
    TaskCancelledError,
    WireFormatError,
    clear_uncharged,
    is_marked_uncharged,
)
from gflow_cli.movie_manifest import (
    CharacterState,
    MovieManifest,
    MovieState,
    SceneState,
)
from gflow_cli.services.character_create import character_create, pending_image_models
from gflow_cli.services.media_recovery import record_local_file, resolve_asset
from gflow_cli.services.model_catalog import check_request_models
from gflow_cli.services.provider_media import refuse_provider_media
from gflow_cli.services.run_lock import run_lock
from gflow_cli.storage import (
    cloud_info_from_path,
    is_cloud_path,
    refuse_cloud_storage_for_local_file,
)

log = structlog.get_logger(__name__)

#: Where a run's progress lines go (Rich markup). The CLI prints them; the MCP server logs
#: them, so nothing reaches stdout under stdio (#1459).
MovieProgress = Callable[[str], None]


def _log_progress(message: str) -> None:
    log.info("movie.progress", message=Text.from_markup(message).plain)


_PROGRESS: ContextVar[MovieProgress] = ContextVar("movie_progress", default=_log_progress)


def _say(message: str) -> None:
    _PROGRESS.get()(message)


_COMMAND = "movie run"
_SCENE_COOLDOWN_S: float = 5.0


# ---------------------------------------------------------------------------
# Core async orchestrator
# ---------------------------------------------------------------------------


# A card-set signature: (title, text, refs, enabled) per card, order-independent.
# Comparing signatures lets consecutive scenes that resolve to the *same* brief
# skip a redundant fetch + reference re-upload + PATCH (the common case, where
# every scene shares the global cards and adds no per-scene override).
_CardSetSignature = tuple[tuple[str, str, tuple[str, ...], bool], ...]


@dataclass
class _BriefSyncCache:
    """Per-run memo of the last brief card-set synced to the project.

    ``_sync_scene_instructions`` runs once per scene, but a movie's scenes usually
    share one global card set. Without this memo every scene would re-fetch the
    brief, re-upload each local reference image, and re-PATCH the identical set —
    N round-trips and N uploads for a set that never changed. Storing the last
    synced signature turns that into one sync for the whole run (plus one extra
    per scene that genuinely overrides the brief, and one to restore it after).
    """

    signature: _CardSetSignature | None = None


def _effective_cards(
    global_cards: tuple[ManifestCard, ...], scene_inst: SceneInstructions | None
) -> tuple[dict[str, ManifestCard], _CardSetSignature]:
    """The card set a scene syncs (global cards, its disables and overrides) and its
    signature."""
    cards_map: dict[str, ManifestCard] = {c.title.casefold(): c for c in global_cards}
    if scene_inst is not None:
        for title in scene_inst.disable:
            key = title.casefold()
            if key in cards_map:
                cards_map[key] = ManifestCard(
                    title=cards_map[key].title,
                    text=cards_map[key].text,
                    ref=cards_map[key].ref,
                    enabled=False,
                )
        for c in scene_inst.card:
            cards_map[c.title.casefold()] = c
    signature: _CardSetSignature = tuple(
        (mc.title, mc.text, tuple(mc.ref), mc.enabled) for _, mc in sorted(cards_map.items())
    )
    return cards_map, signature


async def _sync_scene_instructions(
    client: FlowApiClient,
    project_id: str,
    global_cards: tuple[ManifestCard, ...],
    scene_inst: SceneInstructions | None,
    cache: _BriefSyncCache,
) -> None:
    """Full-sync the scene's effective brief card set to the project.

    The manifest is authoritative: the PATCH **replaces** the project's cards with
    exactly this set (like ``gflow instructions apply``), so any card a user added
    out-of-band in the Flow web UI that is not in the manifest is removed. This
    keeps a version-controlled ``movie.toml`` reproducible; see ``docs/MOVIE.md``.

    ``cache`` skips the fetch/upload/PATCH when the effective set is byte-for-byte
    the set the previous scene already synced.
    """
    cards_map, desired_sig = _effective_cards(global_cards, scene_inst)
    # Skip the network work when this scene's brief is empty or identical to the last
    # synced one. Computed before any I/O so an unchanged set costs nothing.
    if not cards_map or desired_sig == cache.signature:
        return

    # Read-modify-write: fetch first to preserve each card's stable server id.
    brief = await client.get_agent_info(project_id)
    server_cards_map = {c.resolved_title().casefold(): c for c in brief.cards}

    # Imported at call time (not module top) so tests can patch
    # ``gflow_cli.cli_instructions.classify_refs`` and it takes effect here.
    from gflow_cli.cli_instructions import build_card, classify_refs

    final_cards: list[AgentInstruction] = []
    for key, manifest_card in cards_map.items():
        image_ids, char_ids = await classify_refs(client, project_id, manifest_card.ref)

        server_card = server_cards_map.get(key)
        card_id = server_card.id if server_card else ""

        final_cards.append(
            build_card(
                title=manifest_card.title,
                text=manifest_card.text,
                image_ids=image_ids,
                char_ids=char_ids,
                enabled=manifest_card.enabled,
                card_id=card_id,
            )
        )

    await client.patch_agent_info(project_id, enabled=True, cards=tuple(final_cards))
    cache.signature = desired_sig


def _preserve_movie_cap_partials(
    exc: Exception,
    manifest: MovieManifest,
    state: MovieState,
    run_media_ids: list[str],
) -> None:
    if isinstance(exc, CreditCapExceededError):
        completed = [
            state.scenes[scene.id].media_id
            for scene in manifest.scenes
            if scene.id in state.scenes
            and state.scenes[scene.id].status in ("completed", "submitted")
            and state.scenes[scene.id].media_id
            and state.scenes[scene.id].media_id in run_media_ids
        ]
        preserve_credit_cap_partials(exc, completed)


@dataclass(frozen=True)
class MovieRunContext:
    manifest: MovieManifest
    state: MovieState
    state_path: Path
    profile_name: str
    profile_dir: Path
    out_dir: Path
    brief_cache: _BriefSyncCache
    budget: CreditBudget
    # Errors a continue-on-error run swallowed; the first is raised when nothing was delivered.
    errors: list[BaseException] = field(default_factory=list[BaseException])
    # Media ids Flow accepted in this run, attached to that raised error.
    run_media_ids: list[str] = field(default_factory=list[str])
    # Completed scenes generated again because their prompt changed (billed again).
    regenerated: list[str] = field(default_factory=list[str])
    # The queue's submit gate and checkpoint (MCP); None on the CLI.
    on_checkpoint: GenerationCheckpointObserver | None = None


@dataclass(frozen=True)
class SceneOutcome:
    """One scene at the end of a run: ``ok`` (clip on disk), ``billed_not_downloaded``
    (Flow billed it, the clip is only in Flow), ``unconfirmed`` (sent to Flow, which did not
    answer or refused it with the image IP-filter reason; never sent again automatically),
    ``failed``, or ``not_started``."""

    id: str
    status: str
    media_id: str | None
    path: str | None

    @property
    def downloaded(self) -> bool:
        return self.status == "ok"


@dataclass(frozen=True)
class MovieRunResult:
    """What a finished run delivered; ``partial`` when some scenes are not on disk."""

    status: str  # "ok" | "partial"
    scenes: tuple[SceneOutcome, ...]
    regenerated: tuple[str, ...]
    state_path: Path
    handoff_path: Path

    @property
    def partial(self) -> bool:
        return self.status == "partial"


def scene_outcomes(manifest: MovieManifest, state: MovieState) -> tuple[SceneOutcome, ...]:
    """Each manifest scene's outcome, from the run state."""
    outcomes: list[SceneOutcome] = []
    for scene in manifest.scenes:
        st = state.scenes.get(scene.id)
        if st is None:
            outcomes.append(SceneOutcome(scene.id, "not_started", None, None))
        elif st.status in ("completed", "submitted") and _on_disk(st):
            outcomes.append(SceneOutcome(scene.id, "ok", st.media_id, st.local_path))
        elif st.status in ("completed", "submitted") and st.media_id:
            outcomes.append(SceneOutcome(scene.id, "billed_not_downloaded", st.media_id, None))
        elif st.status == "submitting":
            outcomes.append(SceneOutcome(scene.id, "unconfirmed", st.media_id or None, None))
        else:
            outcomes.append(SceneOutcome(scene.id, "failed", st.media_id or None, None))
    return tuple(outcomes)


def _outcome_dict(outcomes: tuple[SceneOutcome, ...]) -> dict[str, Any]:
    return {
        "status": "ok" if all(s.status == "ok" for s in outcomes) else "partial",
        "scenes": [
            {
                "id": s.id,
                "status": s.status,
                "media_id": s.media_id,
                "downloaded": s.downloaded,
                "path": s.path,
            }
            for s in outcomes
        ],
        "completed_media_ids": [
            s.media_id
            for s in outcomes
            if s.media_id and s.status in ("ok", "billed_not_downloaded")
        ],
    }


def movie_progress_message(payload: dict[str, Any]) -> str | None:
    """#1459: one line for ``tasks/get`` while a movie task runs, from its state file."""
    scenes = movie_task_reply(payload, finished=False).get("scenes")
    if not scenes:
        return None
    done = sum(s["status"] == "ok" for s in scenes)
    return f"Movie run: {done}/{len(scenes)} scenes on disk; " + ", ".join(
        f"{s['id']} {s['status']}" for s in scenes
    )


def monotonic_observer(
    observe: GenerationCheckpointObserver,
) -> GenerationCheckpointObserver:
    """#1459: the queue checkpoint across scenes never goes back to "nothing spent".

    The worker's observer is written for one generation: an unbilled refusal resets the
    row to ``claimed``. In a movie, an earlier scene may already have billed, so after any
    accepted scene a refusal is not written, and the accepted media ids accumulate.
    """
    accepted: list[str] = []
    spent = False  # an earlier scene was accepted, or its submit was never refused
    attempting = False

    def wrapped(cp: GenerationCheckpoint) -> None:
        nonlocal spent, attempting
        if cp.phase == "submit_attempted":
            spent = spent or attempting
            attempting = True
        elif cp.phase == "submit_refused":
            attempting = False
            if spent:
                return
        else:
            spent = True
            attempting = False
        accepted.extend(m for m in cp.media_ids if m not in accepted)
        observe(replace(cp, media_ids=tuple(accepted)) if accepted else cp)

    return wrapped


def result_to_dict(result: MovieRunResult) -> dict[str, Any]:
    """The JSON shape an MCP caller receives."""
    return _outcome_dict(result.scenes) | {
        "regenerated": list(result.regenerated),
        "state_path": str(result.state_path),
        "handoff_path": str(result.handoff_path),
    }


def result_path_for(state_path: Path, task_id: str) -> Path:
    """Where a completed queued run leaves its result: beside the state file, per task, so
    a later run of the same manifest never changes that task's reply. A failed or cancelled
    task has no file; its reply reads the manifest's current state."""
    stem = state_path.stem.replace("-state", "")
    return state_path.with_name(f"{stem}-result-{task_id}.json")


def movie_task_reply(
    payload: dict[str, Any], *, finished: bool, task_id: str = ""
) -> dict[str, Any]:
    """#1459: a movie task's reply members.

    A finished run's come from the result file it left; a run that failed, was cancelled
    or is still running reports each scene from its state file, so the caller always sees
    which scenes Flow billed. ``status`` is set by the caller (``completed`` / ``failed``),
    and ``partial`` says whether some scenes are not on disk.
    """
    manifest_path = Path(str(payload["manifest_path"]))
    state_path = MovieState.state_path_for(manifest_path)
    result: dict[str, Any] | None = None
    if finished:
        try:
            result = json.loads(result_path_for(state_path, task_id).read_text("utf-8"))
        except (OSError, ValueError):
            result = None
    if result is None:
        try:
            manifest = MovieManifest.from_toml_path(manifest_path)
            state = MovieState.load(state_path, title=manifest.title, project=manifest.project)
        except (ConfigurationError, OSError, ValueError):
            return {"run_id": payload.get("run_id"), "state_path": str(state_path)}
        result = _outcome_dict(scene_outcomes(manifest, state))
        result["state_path"] = str(state_path)
    status = result.pop("status", "partial")
    scenes: list[dict[str, Any]] = result.get("scenes", [])
    return {
        **result,
        "partial": status != "ok",
        "run_id": payload.get("run_id"),
        "files": [str(s["path"]) for s in scenes if s.get("path")],
    }


async def run_manifest(
    manifest_path: Path,
    *,
    out_dir: Path,
    profile_name: str,
    profile_dir: Path,
    max_credits: int,
    fail_fast: bool,
    owner: str,
    settings: Settings | None = None,
    on_checkpoint: GenerationCheckpointObserver | None = None,
    check: Callable[[MovieManifest], str | None] | None = None,
) -> MovieRunResult:
    """Run a manifest file as one queued task (#1459): lock it, resume from its state
    file, and leave the result beside it for ``tasks/get``. The manifest is read under the
    lock, so a write by the tool is never read half done."""
    state_path = MovieState.state_path_for(manifest_path)
    with run_lock(manifest_path, owner):
        manifest = MovieManifest.from_toml_path(manifest_path)
        state = MovieState.load(state_path, title=manifest.title, project=manifest.project)
        manifest.check_new_character_names(state.characters)  # #1808, as the tool orders it
        refuse_provider_media(manifest.card_refs(), route="movie.run")
        refusal = check(manifest) if check is not None else None
        if refusal is not None:
            raise ConfigurationError(detail=refusal)
        result = await run_movie(
            manifest=manifest,
            state=state,
            state_path=state_path,
            profile_name=profile_name,
            profile_dir=profile_dir,
            out_dir=out_dir,
            continue_on_error=not fail_fast,
            max_credits=max_credits,
            settings=settings,
            on_checkpoint=on_checkpoint,
        )
        result_path_for(state_path, owner).write_text(
            json.dumps(result_to_dict(result), indent=2), encoding="utf-8"
        )
    return result


def _on_disk(scene_state: SceneState) -> bool:
    """The scene's clip is stored. A cloud ``local_path`` is trusted as stored: checking it
    would re-download every run."""
    path = scene_state.local_path
    return bool(path) and (is_cloud_path(path) or Path(path).is_file())


def needs_fetch(scene_state: SceneState) -> bool:
    """#1717: Flow billed the scene (it has a media id) but its clip is not on disk."""
    return (
        scene_state.status in ("completed", "submitted")
        and bool(scene_state.media_id)
        and not _on_disk(scene_state)
    )


async def _fetch_billed_clip(
    client: FlowApiClient, scene: Scene, scene_state: SceneState, context: MovieRunContext
) -> None:
    """#1717: download a billed scene's clip by its media id. Submits nothing, spends nothing.

    shortcut: writes to the local output dir even under a cloud ``storage_uri``, like
    ``gflow data download``; route it through the storage layer if a user needs cloud here.
    """
    media_id = scene_state.media_id
    _say(f"  Scene {scene.id!r} — billed, not downloaded; fetching {media_id}…")
    try:
        await _fetch_one(client, scene, scene_state, context)
    except Exception as exc:  # noqa: BLE001 - a fetch spends nothing; it must not end the run
        log.warning(
            "movie.refetch_failed",
            scene_id=scene.id,
            media_id=media_id,
            error_class=type(exc).__name__,
        )
        context.errors.append(_typed_fetch_error(exc, media_id))
        _say(f"    [yellow]Fetch failed:[/yellow] {escape(str(exc))}")


async def _fetch_one(
    client: FlowApiClient, scene: Scene, scene_state: SceneState, context: MovieRunContext
) -> None:
    media_id = scene_state.media_id
    try:  # the catalog row, as `gflow data download` uses it: its project id comes first
        asset = resolve_asset(media_id, profile=context.profile_name, route="movie.run")
    except DataStoreError:
        asset = None
    project_id = (asset.flow_project_id if asset else None) or context.manifest.project
    clip = await recover_clip(
        client.page, project_id=project_id, media_id=media_id, out_dir=context.out_dir
    )
    context.state.scenes[scene.id] = replace(
        scene_state,
        local_path=str(clip.path),
        flow_operation_id=clip.workflow_id,
        status="completed",
    )
    context.state.save(context.state_path)
    if asset is not None:
        try:  # the local_files row, so `gflow data list` sees the copy
            record_local_file(asset, clip.path, clip.bytes, workflow_id=clip.workflow_id)
        except (DataStoreError, OSError) as exc:
            log.warning("movie.refetch_not_catalogued", media_id=media_id, error=str(exc))
    _say(f"    saved: {clip.path}")


def _typed_fetch_error(exc: BaseException, media_id: str) -> GFlowError:
    """A fetch failure as a GFlowError, so a run that delivered nothing exits with a typed
    code. The clip is billed and still in Flow."""
    if isinstance(exc, GFlowError):
        return exc
    typed = MediaDownloadError(
        media_id=media_id,
        detail=f"fetching billed clip {media_id} failed ({type(exc).__name__})",
        remediation_hint=recoverable_clip_hint(media_id),
        retryable=False,
    )
    typed.__cause__ = exc
    return typed


def _scene_observer(
    context: MovieRunContext, scene: Scene, prompt: str
) -> GenerationCheckpointObserver:
    """#1459: record a scene as `submitting` the moment its submit passes the gate.

    Between that moment and Flow's acceptance a crash leaves no media id; a resume must not
    send the scene again, because Flow may have taken (and billed) it. A refusal Flow did not
    charge restores the scene's previous record.
    """
    previous = context.state.scenes.get(scene.id)

    def observe(cp: GenerationCheckpoint) -> None:
        if context.on_checkpoint is not None:
            context.on_checkpoint(cp)  # the queue's gate first: a cancel stops before the record
        if cp.phase == "submit_attempted":
            context.state.scenes[scene.id] = SceneState(
                media_id="",
                flow_operation_id=None,
                local_path=None,
                status="submitting",
                prompt=prompt,
                style_hash=resume_hash(prompt),
            )
            context.state.save(context.state_path)
        elif cp.phase == "submit_refused":
            if previous is None:
                context.state.scenes.pop(scene.id, None)
            else:
                context.state.scenes[scene.id] = previous
            context.state.save(context.state_path)

    return observe


def _record_submitted(context: MovieRunContext, scene: Scene, prompt: str, media_id: str) -> None:
    """#1459: Flow accepted the scene. From here a stopped run fetches it, never re-submits."""
    context.state.scenes[scene.id] = SceneState(
        media_id=media_id,
        flow_operation_id=None,
        local_path=None,
        status="submitted",
        prompt=prompt,
        style_hash=resume_hash(prompt),
    )
    context.state.save(context.state_path)


def _record_scene_success(
    video_result: Any,
    scene: Scene,
    prompt: str,
    reference_entities: tuple[str, ...],
    context: MovieRunContext,
    run_media_ids: list[str] | None,
) -> None:
    if run_media_ids is not None:
        run_media_ids.append(video_result.status.media_id)
    local_path_str = str(video_result.local_path) if video_result.local_path is not None else None
    context.state.scenes[scene.id] = SceneState(
        media_id=video_result.status.media_id,
        flow_operation_id=video_result.flow_operation_id,
        local_path=local_path_str,
        status="completed",
        prompt=prompt,
        consistency_method="entity" if reference_entities else "text",
        style_hash=resume_hash(prompt),
    )
    context.state.save(context.state_path)
    try:
        context.budget.record_spend(video_result.quoted_credits)
    except CreditCapExceededError as exc:
        exc.completed_media_ids = [video_result.status.media_id]
        raise


def _handle_scene_failure(
    exc: Exception,
    scene: Scene,
    prompt: str,
    reference_entities: tuple[str, ...],
    context: MovieRunContext,
    run_media_ids: list[str] | None,
) -> None:
    scene_media_ids = getattr(exc, "completed_media_ids", [])
    billed_quote = getattr(exc, "quoted_credits", None)
    # This submit's own outcome, read before the run-wide marking below rewrites it.
    scene_charged = "no" if is_marked_uncharged(exc) else getattr(exc, "charged", "maybe")
    prior_work_billed = bool(set(run_media_ids or []) - set(scene_media_ids)) or (
        bool(scene_media_ids) and not isinstance(exc, CreditCapExceededError)
    )
    if run_media_ids is not None:
        run_media_ids.extend(
            media_id for media_id in scene_media_ids if media_id not in run_media_ids
        )
    if context.budget.remaining is not None and (billed_quote is not None or scene_media_ids):
        if billed_quote is None:
            context.budget.remaining = 0
        else:
            context.budget.record_spend(billed_quote)
    _preserve_movie_cap_partials(exc, context.manifest, context.state, run_media_ids or [])
    mark_prior_work_billed(exc, prior_work_billed)
    log.error(
        "movie.scene_failed",
        scene_id=scene.id,
        error=str(exc),
        exc_info=True,
    )
    if not scene_media_ids and _keeps_record(
        context.state.scenes.get(scene.id), exc, scene_charged
    ):
        return
    billing_unknown = _billing_unknown_refusal(exc, scene_charged)
    if billing_unknown and isinstance(exc, GFlowError):
        exc.remediation = (
            f"{exc.remediation} Flow may have charged for scene {scene.id!r}, so a re-run does "
            "not send it again: check the Flow project, then give the scene a new id to "
            "generate it again."
        )
        exc.next_action = "reconcile"
    context.state.scenes[scene.id] = _failed_scene_state(
        exc,
        prompt,
        scene_media_ids,
        degraded=bool(reference_entities),
        billing_unknown=billing_unknown,
    )
    context.state.save(context.state_path)


def _billing_unknown_refusal(exc: Exception, charged: str) -> bool:
    """#2232: Flow filtered the output (#2215) and may have billed the attempt.

    ``charged`` alone cannot decide: every content refusal reads ``maybe`` by class default,
    and an ordinary safety refusal must stay retryable with a corrected prompt. The reason is
    read from the text because a render Flow reports as failed is a plain ``FlowApiError``.
    """
    return charged != "no" and IMAGE_OUTPUT_IP_FILTER_REASON in str(exc)


def _keeps_record(current: SceneState | None, exc: Exception, charged: str) -> bool:
    """A failure that carries no media id keeps the record the submit observer left: a
    delivered clip stays on record (a refused regeneration must not erase it), and a scene
    sent without an answer stays ``submitting``, so a resume never sends it twice, unless
    the error proves Flow took nothing or is a content refusal (``_failed_scene_state``
    decides that record)."""
    if current is None:
        return False
    if current.status == "completed":
        return True
    return (
        current.status == "submitting"
        and charged != "no"
        and not isinstance(exc, ContentPolicyError)
    )


def _failed_scene_state(
    exc: Exception,
    prompt: str,
    scene_media_ids: list[str],
    *,
    degraded: bool,
    billing_unknown: bool,
) -> SceneState:
    """The record a failed scene leaves. A content-safety refusal rendered nothing; other
    billed failures (a failed download, a timeout) may have a clip in Flow, so the scene
    stays fetchable (#1717). A refusal whose billing is unknown has no clip to fetch and
    stays ``submitting``, so a resume never sends it twice (#2232)."""
    fetchable = bool(scene_media_ids) and not isinstance(exc, ContentPolicyError)
    status = "completed" if fetchable else "failed"
    # A render Flow returned as refused names its clip only here; it proves no charge.
    refused_id = getattr(exc, "operation_id", "") if billing_unknown else ""
    return SceneState(
        media_id=scene_media_ids[0] if scene_media_ids else refused_id,
        flow_operation_id=None,
        local_path=None,
        status="submitting" if billing_unknown else status,
        prompt=prompt,
        consistency_method="degraded" if degraded and isinstance(exc, WireFormatError) else "text",
        style_hash=resume_hash(prompt),
    )


async def _run_one_scene(
    *,
    client: FlowApiClient,
    recorder: OperationRecorder,
    scene: Scene,
    context: MovieRunContext,
    generated_any: bool,
    run_media_ids: list[str] | None = None,
    continue_on_error: bool,
) -> Path | None:
    """Generate one scene clip and persist its state.

    Returns the local video path on success, ``None`` on a handled failure
    (continue_on_error).  Re-raises on an unhandled failure (fail-fast).
    """
    prompt = compose_prompt(context.manifest.style, scene, context.manifest.characters)
    reference_entities: tuple[str, ...] = ()

    try:
        reference_entities = _resolve_entities(scene, context.manifest, context.state)
        reference_entity_names = _resolve_entity_names(scene, context.manifest)
        if generated_any:
            await asyncio.sleep(_SCENE_COOLDOWN_S)

        await _sync_scene_instructions(
            client=client,
            project_id=context.manifest.project,
            global_cards=context.manifest.instructions,
            scene_inst=scene.instructions,
            cache=context.brief_cache,
        )

        video_result = await _generate_scene(
            client=client,
            recorder=recorder,
            scene=scene,
            prompt=prompt,
            reference_entities=reference_entities,
            reference_entity_names=reference_entity_names,
            profile_name=context.profile_name,
            profile_dir=context.profile_dir,
            out_dir=context.out_dir,
            project_id=context.manifest.project,
            max_credits=context.budget.max_credits,
            on_accepted=lambda media_id: _record_submitted(context, scene, prompt, media_id),
            on_checkpoint=_scene_observer(context, scene, prompt),
        )
        _record_scene_success(
            video_result, scene, prompt, reference_entities, context, run_media_ids
        )
        _say(f"    saved: {video_result.local_path}")
        return video_result.local_path

    except Exception as exc:
        _handle_scene_failure(
            exc,
            scene,
            prompt,
            reference_entities,
            context,
            run_media_ids,
        )
        if continue_on_error and not isinstance(exc, (CreditCapExceededError, TaskCancelledError)):
            _say(f"    [red]Scene failed:[/red] {escape(str(exc))}")
            context.errors.append(exc)
            return None
        if run_media_ids and isinstance(exc, GFlowError):
            exc.completed_media_ids = list(run_media_ids)
        # The reverse of _is_partial: an earlier scene's failure may have billed (#1968).
        if any(_may_have_billed(err) for err in context.errors):
            _mark_possibly_billed_run(exc)
        raise


def _write_handoff(
    manifest: MovieManifest,
    state: MovieState,
    state_path: Path,
    out_dir: Path,
    include_prompts: bool,
) -> Path:
    """Write the versioned handoff manifest alongside the state file."""
    handoff = build_handoff(manifest, state, out_dir=out_dir, include_prompts=include_prompts)
    handoff_path = state_path.with_name(state_path.stem.replace("-state", "") + "-handoff.json")
    handoff_path.parent.mkdir(parents=True, exist_ok=True)
    handoff_path.write_text(json.dumps(handoff, indent=2, ensure_ascii=False), encoding="utf-8")
    _say(f"  handoff: {handoff_path}")
    return handoff_path


async def run_movie(
    *,
    manifest: MovieManifest,
    state: MovieState,
    state_path: Path,
    profile_name: str,
    profile_dir: Path,
    out_dir: Path,
    continue_on_error: bool,
    stitch: bool = False,
    max_credits: int | None = None,
    progress: MovieProgress | None = None,
    settings: Settings | None = None,
    on_checkpoint: GenerationCheckpointObserver | None = None,
) -> MovieRunResult:
    """Run the movie and report what it delivered.

    ``progress`` receives each progress line; without it they are logged. A run that
    delivered no scene raises the first scene error it swallowed (#1717).
    """
    token = _PROGRESS.set(progress) if progress is not None else None
    try:
        return await _run_movie(
            manifest=manifest,
            state=state,
            state_path=state_path,
            profile_name=profile_name,
            profile_dir=profile_dir,
            out_dir=out_dir,
            continue_on_error=continue_on_error,
            stitch=stitch,
            max_credits=max_credits,
            settings=settings or get_settings(),
            on_checkpoint=on_checkpoint,
        )
    finally:
        if token is not None:
            _PROGRESS.reset(token)


async def _run_movie(
    *,
    manifest: MovieManifest,
    state: MovieState,
    state_path: Path,
    profile_name: str,
    profile_dir: Path,
    out_dir: Path,
    continue_on_error: bool,
    stitch: bool,
    max_credits: int | None,
    settings: Settings,
    on_checkpoint: GenerationCheckpointObserver | None,
) -> MovieRunResult:
    if stitch:
        # ffmpeg concatenates the clips from disk (#1008).
        refuse_cloud_storage_for_local_file(settings.storage_uri, "movie run --stitch")
    recorder = OperationRecorder.open(settings)
    include_prompts = getattr(settings, "history_prompts", "store") == "store"
    budget = CreditBudget(max_credits)
    errors: list[BaseException] = []
    run_media_ids: list[str] = []
    regenerated: list[str] = []
    handoff_path = state_path

    try:
        # A run with any UI scene launches headed for the whole run (SCENARIO.md row 34),
        # except a plain movie, a measured headless UI surface (#1554).
        routes = _planned_routes(manifest, max_credits)
        visibility = await video_client_visibility(settings, profile_dir, routes)
        plain = _plain_movie(manifest) and settings.flow_host != "labs.google"
        if plain:
            visibility = ui_surface_visibility(settings, _COMMAND)
        context = MovieRunContext(
            manifest=manifest,
            state=state,
            state_path=state_path,
            profile_name=profile_name,
            profile_dir=profile_dir,
            out_dir=out_dir,
            # One memo for the whole run so scenes sharing a brief sync it once.
            brief_cache=_BriefSyncCache(),
            budget=budget,
            errors=errors,
            run_media_ids=run_media_ids,
            regenerated=regenerated,
            on_checkpoint=on_checkpoint,
        )
        await _refuse_retired_models(context, recorder, visibility)
        async with FlowApiClient(
            profile_dir=profile_dir,
            out_dir=out_dir,
            visibility=visibility,
            measured_ui_surface=plain and visibility is BrowserVisibility.HEADLESS,
        ) as client:
            if _manifest_needs_instruction_sync(manifest, state):
                await _refuse_instructions_and_recover_billed(client, context, settings.flow_host)
            # ------------------------------------------------------------------
            # Phase 1: Characters — create native (entity-identity) characters.
            # text-identity characters need no creation; they are folded into
            # the composed prompt. entity-identity characters become a Flow
            # CHARACTER entity (face + optional body + optional embedded voice)
            # whose id is later attached as a reference to R2V scenes.
            # ------------------------------------------------------------------
            await _create_movie_characters(
                client=client,
                recorder=recorder,
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name=profile_name,
                profile_dir=profile_dir,
            )

            # ------------------------------------------------------------------
            # Scenes — one scene = one clip = one generation
            # ------------------------------------------------------------------
            await _run_scenes(client, recorder, context, continue_on_error=continue_on_error)

    finally:
        recorder.close()
        # Always write the handoff manifest (pure projection of run state).
        handoff_path = _write_handoff(manifest, state, state_path, out_dir, include_prompts)

    delivered = _print_summary(manifest=manifest, state=state)

    if stitch:
        completed = [Path(s.local_path) for s in delivered if s.local_path]
        if len(completed) >= 2:
            preview = out_dir / "preview.mp4"
            _ffmpeg_concat(completed, preview)
            if preview.exists():
                _say(f"  [dim]stitch preview:[/dim] {preview}")
        else:
            _say("  [dim]stitch skipped — need ≥2 completed clips.[/dim]")

    partial = _is_partial(delivered, manifest, errors, run_media_ids)
    return MovieRunResult(
        status="partial" if partial else "ok",
        scenes=scene_outcomes(manifest, state),
        regenerated=tuple(regenerated),
        state_path=state_path,
        handoff_path=handoff_path,
    )


def _may_have_billed(exc: BaseException) -> bool:
    """True when *exc* does not prove Flow was never billed."""
    if isinstance(exc, GFlowError):
        return exc.charged != "no"
    return not is_marked_uncharged(exc)


def _mark_possibly_billed_run(exc: BaseException) -> None:
    """Withdraw a ``charged="no"`` claim when another scene in the run may have billed."""
    if isinstance(exc, GFlowError):
        if exc.charged == "no":
            was_retryable = exc.resolved_next_action() in RETRY_ACTIONS
            exc.charged = "maybe"
            if was_retryable:
                exc.next_action = "reconcile"
                exc.retryable = False
            # A cancel's own hint says nothing was charged, which is no longer claimed.
            if was_retryable or isinstance(exc, TaskCancelledError):
                exc.remediation = (
                    "Another scene in this run may have been billed by Flow; "
                    "check Flow before re-running."
                )
    else:
        clear_uncharged(exc)


def _is_partial(
    delivered: list[SceneState],
    manifest: MovieManifest,
    errors: list[BaseException],
    run_media_ids: list[str],
) -> bool:
    """#1717: False when every scene is on disk, True when some are; none raises the first error.

    The raised error carries every media id this run billed, like the fail-fast path, and never
    reports ``charged="no"`` when another scene in the same run may have billed.
    """
    if len(delivered) == len(manifest.scenes):
        return False
    if not delivered and errors:
        error = errors[0]
        if run_media_ids:
            if isinstance(error, GFlowError):
                error.completed_media_ids = list(run_media_ids)
            if isinstance(error, Exception):
                mark_prior_work_billed(error, True)
        elif any(_may_have_billed(err) for err in errors):
            _mark_possibly_billed_run(error)
        raise error
    return True


async def _run_scenes(
    client: FlowApiClient,
    recorder: OperationRecorder,
    context: MovieRunContext,
    *,
    continue_on_error: bool,
) -> None:
    """Scenes — one scene = one clip = one generation; then fetch billed clips not on disk."""
    _say("\n[bold]Scenes[/bold]")
    # Collected before any generation runs, so a cap or fail-fast stop on an earlier scene
    # still fetches a later billed one.
    to_fetch = _billed_clips_to_fetch(context)

    try:
        await _generate_scenes(client, recorder, context, continue_on_error)
    except Exception:
        await _fetch_billed_after_stop(client, to_fetch, context)
        raise
    await _fetch_billed_clips(client, to_fetch, context)


async def _fetch_billed_after_stop(
    client: FlowApiClient, to_fetch: list[tuple[Scene, SceneState]], context: MovieRunContext
) -> None:
    """Fetch billed clips while the run's stop error propagates; that error is the one
    reported, so a failed fetch is only logged."""
    try:
        await _fetch_billed_clips(client, to_fetch, context)
    except Exception as fetch_exc:  # noqa: BLE001 - the run's own error is the one to report
        log.warning("movie.refetch_after_stop_failed", error_class=type(fetch_exc).__name__)


def _billed_clips_to_fetch(context: MovieRunContext) -> list[tuple[Scene, SceneState]]:
    """Unchanged scenes Flow billed whose clip is not on disk (#1717)."""
    manifest, state = context.manifest, context.state
    found: list[tuple[Scene, SceneState]] = []
    for scene in manifest.scenes:
        scene_state = state.scenes.get(scene.id)
        if (
            scene_state is not None
            and needs_fetch(scene_state)
            # A submitted scene is never generated again, so it is fetched even if its
            # prompt changed since.
            and (
                scene_state.status == "submitted"
                or not scene_state.is_stale_for(
                    compose_prompt(manifest.style, scene, manifest.characters)
                )
            )
        ):
            found.append((scene, scene_state))
    return found


async def _fetch_billed_clips(
    client: FlowApiClient, to_fetch: list[tuple[Scene, SceneState]], context: MovieRunContext
) -> None:
    # After the generations: a clip's route replaces the page (migrated_recover).
    for scene, scene_state in to_fetch:
        await _fetch_billed_clip(client, scene, scene_state, context)


def _handled_before(scene: Scene, scene_state: SceneState, context: MovieRunContext) -> bool:
    """True when an earlier run already settled this scene (delivered, to be fetched, or sent
    and possibly billed); False when it must be generated, including a changed prompt."""
    if not _scene_settled(context.manifest, scene, scene_state):
        if scene_state.status == "completed":
            _say(f"  Scene {scene.id!r} — prompt/style changed since last run; regenerating.")
            context.regenerated.append(scene.id)
        return False
    if scene_state.status == "submitting":
        _say(
            f"  [yellow]Scene {scene.id!r} — sent to Flow by an earlier run, and Flow may have "
            "charged for it; not sent again.[/yellow] Check the Flow project; give the scene a "
            "new id to generate it again."
        )
    elif scene_state.status == "completed" and not needs_fetch(scene_state):
        _say(f"  [dim]Scene {scene.id!r} — already generated, skipping.[/dim]")
    return True


def _scene_settled(manifest: MovieManifest, scene: Scene, scene_state: SceneState | None) -> bool:
    """True when an earlier run settled the scene, so this run never generates it: Flow
    accepted it (``submitted``), it was sent and may have been billed (``submitting``, never
    sent again), or it completed with an unchanged prompt."""
    if scene_state is None:
        return False
    if scene_state.status in ("submitted", "submitting"):
        return True
    return scene_state.status == "completed" and not scene_state.is_stale_for(
        compose_prompt(manifest.style, scene, manifest.characters)
    )


async def _generate_scenes(
    client: FlowApiClient,
    recorder: OperationRecorder,
    context: MovieRunContext,
    continue_on_error: bool,
) -> None:
    """Generate each pending scene in order; completed scenes are skipped or fetched."""
    generated_any = False
    for scene in context.manifest.scenes:
        scene_state = context.state.scenes.get(scene.id)
        if scene_state is not None and _handled_before(scene, scene_state, context):
            generated_any = True
            continue

        _say(f"\n  Generating scene [bold]{scene.id!r}[/bold]…")
        await _run_one_scene(
            client=client,
            recorder=recorder,
            scene=scene,
            context=context,
            generated_any=generated_any,
            run_media_ids=context.run_media_ids,
            continue_on_error=continue_on_error,
        )
        generated_any = True


# ---------------------------------------------------------------------------
# Character creation helper (entity identity)
# ---------------------------------------------------------------------------


async def _create_movie_characters(
    *,
    client: FlowApiClient,
    recorder: OperationRecorder,
    manifest: MovieManifest,
    state: MovieState,
    state_path: Path,
    profile_name: str,
    profile_dir: Path,
) -> None:
    entity_chars = _pending_characters(manifest, state)
    if entity_chars:
        _say("\n[bold]Characters[/bold]")
    for char in entity_chars:
        _say(f"\n  Creating character [bold]{char.name}[/bold]…")
        await _create_character(
            client=client,
            recorder=recorder,
            char=char,
            project_id=manifest.project,
            profile_name=profile_name,
            profile_dir=profile_dir,
            state=state,
            state_path=state_path,
        )


def _pending_characters(manifest: MovieManifest, state: MovieState) -> list[Character]:
    """Entity-identity characters no earlier run finished creating."""
    return [
        char
        for char in manifest.characters.values()
        if char.identity == "entity" and char.name not in state.characters
    ]


async def _refuse_retired_models(
    context: MovieRunContext, recorder: OperationRecorder, visibility: BrowserVisibility
) -> None:
    """#2068: refuse before the run creates or bills anything, so a retired model on a later
    scene never stops a run that already billed an earlier one. Clips an earlier run billed are
    still fetched."""
    manifest, state = context.manifest, context.state
    models: list[VideoModel | ImageModel | None] = []
    for scene in _pending_scenes(manifest, state):
        with contextlib.suppress(ValueError):  # an invalid scene fails on its own when it runs
            models.append(VideoModel.from_cli(scene.model))
    for char in _pending_characters(manifest, state):
        prior = recorder.repository.find_incomplete_character(manifest.project, char.name.strip())
        models += pending_image_models(prior, *_character_requests(char))
    try:
        check_request_models(context.profile_dir, models)
    except ConfigurationError:
        if to_fetch := _billed_clips_to_fetch(context):
            try:
                async with FlowApiClient(
                    profile_dir=context.profile_dir, out_dir=context.out_dir, visibility=visibility
                ) as client:
                    await _fetch_billed_after_stop(client, to_fetch, context)
            except Exception as start_exc:  # noqa: BLE001 - the refusal is the one to report
                log.warning("movie.refetch_after_stop_failed", error_class=type(start_exc).__name__)
        raise


def _character_requests(
    char: Character,
) -> tuple[CharacterImageRequest, CharacterImageRequest | None]:
    """The face (slot 0) and optional body (slot 1) image requests of ``char``."""
    # identity == "entity" guarantees a face_prompt (validated in the manifest
    # parser), so this is never None for the characters we create here.
    face = CharacterImageRequest(
        prompt=char.face_prompt or "",
        model=char.model,
        image_reference_index=0,
    )
    body: CharacterImageRequest | None = None
    if char.body_prompt:
        body = CharacterImageRequest(
            prompt=char.body_prompt,
            model=char.model,
            image_reference_index=1,
        )
    return face, body


async def _create_character(
    *,
    client: FlowApiClient,
    recorder: OperationRecorder,
    char: Character,
    project_id: str,
    profile_name: str,
    profile_dir: Path,
    state: MovieState,
    state_path: Path,
) -> None:
    """Create one native (entity-identity) character and persist its state.

    Builds the face (slot 0) and optional body (slot 1) image requests, runs
    the persist-before-spend ``character_create`` saga (forwarding the
    manifest character's ``voice`` so it is embedded on the entity — the
    preferred identity-carrying path, council C2), then records the resulting
    ``entity_id`` + downloaded image paths to the crash-recoverable run state
    immediately (persist-before-spend discipline).
    """
    face, body = _character_requests(char)
    result = await character_create(
        client,
        recorder,
        profile_name=profile_name,
        profile_dir=profile_dir,
        project_id=project_id,
        name=char.name,
        face=face,
        body=body,
        voice=char.voice,
    )

    image_paths: list[str | None] = []
    for p in result.image_paths:
        if p is None:
            image_paths.append(None)
        elif hasattr(p, "as_posix"):
            image_paths.append(p.as_posix())  # type: ignore[union-attr]
        else:
            image_paths.append(str(p))

    state.characters[char.name] = CharacterState(
        entity_id=result.entity_id,
        image_paths=image_paths,
    )
    state.save(state_path)
    _say(f"    entity_id: {result.entity_id}")
    for slot, p in enumerate(image_paths):
        if slot == 0:
            label = "face"
        elif slot == 1:
            label = "body"
        else:
            label = f"slot{slot}"
        path_display = p or "(unavailable)"
        _say(f"    {label}: {path_display}")
    for warning in result.warnings:
        _say(f"    [yellow]{escape(describe_result_warning(warning))}[/yellow]")


def _resolve_entities(
    scene: Scene,
    manifest: MovieManifest,
    state: MovieState,
) -> tuple[str, ...]:
    """Resolve a scene's entity-identity characters to their created entity ids.

    For each character named by *scene* whose manifest identity is ``"entity"``,
    look up its ``entity_id`` in the run state.  Raises :class:`ConfigurationError`
    (pre-flight fail-loud) if an entity-identity character was never created —
    the reference is never silently dropped (council C4).  text-identity
    characters contribute no entities (they are folded into the prompt).
    """
    entities: list[str] = []
    for name in scene.characters:
        char = manifest.characters.get(name)
        if char is None or char.identity != "entity":
            continue
        cstate = state.characters.get(name)
        if cstate is None or not cstate.entity_id:
            msg = (
                f"Scene {scene.id!r} references entity-identity character {name!r} "
                "but no entity was created for it (missing entity_id in run state)."
            )
            raise ConfigurationError(msg)
        entities.append(cstate.entity_id)
    return tuple(entities)


def _resolve_entity_names(
    scene: Scene,
    manifest: MovieManifest,
) -> tuple[str, ...]:
    """Return the display names of entity-identity characters named by *scene*.

    Parallel to :func:`_resolve_entities` — produces the same characters in the
    same order, but returns the character *name* (display name) rather than the
    entity id.  These names are passed to the UI picker so it can select tiles
    by their visible label instead of a UUID (which the picker never displays).
    text-identity characters are excluded (they produce no entity reference).
    """
    names: list[str] = []
    for name in scene.characters:
        char = manifest.characters.get(name)
        if char is None or char.identity != "entity":
            continue
        names.append(name)
    return tuple(names)


# ---------------------------------------------------------------------------
# Scene generation helper
# ---------------------------------------------------------------------------


def _scene_request(
    scene: Scene,
    prompt: str,
    *,
    reference_entities: tuple[str, ...] = (),
    reference_entity_names: tuple[str, ...] = (),
    max_credits: int | None = None,
) -> GenerateVideoRequest:
    # R2V needs at least one reference (image or, in P2, entity). P1 has none,
    # so a named-character scene degrades to T2V (text identity in the prompt).
    use_r2v = bool(scene.characters) and bool(reference_entities)
    return GenerateVideoRequest(
        prompt=prompt,
        mode=Mode.R2V if use_r2v else Mode.T2V,
        aspect=Aspect.from_cli(scene.aspect),
        model=VideoModel.from_cli(scene.model),
        duration=scene.duration,
        count=scene.count,
        reference_entities=reference_entities,
        reference_entity_names=reference_entity_names,
        max_credits=max_credits,
    )


def has_display() -> bool:
    """A headed browser can open here: always on Windows and macOS, else when X11 or
    Wayland is reachable."""
    return sys.platform in ("win32", "darwin") or bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    )


def mcp_refusal(manifest: MovieManifest, flow_host: str) -> str | None:
    """Why this manifest cannot run for an MCP caller here, or None (#1459).

    Checked by the tool before anything is stored, and again by the worker before the run,
    so a manifest changed on disk after it was queued cannot skip it.
    """
    for card in manifest.instructions + tuple(
        c for s in manifest.scenes if s.instructions for c in s.instructions.card
    ):
        for ref in card.ref:
            if not is_media_uuid(ref):
                return (
                    f"Instruction card {card.title!r} references {ref!r}. Over MCP, card "
                    "references must be Flow media ids: a name or a path would be looked up "
                    "on the server's disk."
                )
    if flow_host != "labs.google" and uses_cards_or_face_prompts(manifest):
        return (
            "This manifest has instruction cards or face-prompt characters. On an account "
            "served flow.google.com, gflow cannot drive instruction cards or face-prompt "
            "characters yet (#639, #1587). Remove them, or describe characters in text."
        )
    if not _plain_movie(manifest) and not has_display():
        return (
            "This manifest has characters or instruction cards, which need a headed browser, "
            "and this server has no display; browser_visibility cannot make that surface "
            "headless. Run a plain manifest (neither) here, or this one where a display is "
            "available."
        )
    return None


def uses_cards_or_face_prompts(manifest: MovieManifest) -> bool:
    """Instruction cards or face-prompt characters: surfaces gflow cannot drive on an
    account served flow.google.com yet (#639, #1587)."""
    return bool(
        manifest.instructions
        or any(s.instructions for s in manifest.scenes)
        or any(c.face_prompt for c in manifest.characters.values())
    )


def _pending_scenes(manifest: MovieManifest, state: MovieState) -> list[Scene]:
    """Scenes that will reach ``_run_one_scene`` (not skipped by ``_handled_before``)."""
    return [s for s in manifest.scenes if not _scene_settled(manifest, s, state.scenes.get(s.id))]


def _manifest_needs_instruction_sync(manifest: MovieManifest, state: MovieState) -> bool:
    """True when at least one unskipped scene will sync non-empty instruction cards."""
    return any(
        _effective_cards(manifest.instructions, s.instructions)[0]
        for s in _pending_scenes(manifest, state)
    )


def _prefers_migrated(manifest: MovieManifest, scene: Scene) -> bool:
    """True when an ``auto`` run sends this scene to flow.google.com."""
    from gflow_cli.api.transports._mc_common import migrated_can_serve  # noqa: PLC0415

    entity_names = _resolve_entity_names(scene, manifest)
    try:
        req = _scene_request(
            scene,
            compose_prompt(manifest.style, scene, manifest.characters),
            reference_entities=entity_names,
            reference_entity_names=entity_names,
        )
    except ValueError:
        return False  # the scene fails on its own when it runs, and switches nothing
    return migrated_can_serve(req, manifest.project)


def _card_sync_after_switch(
    manifest: MovieManifest, state: MovieState, synced: _CardSetSignature | None
) -> bool:
    """True when a pending scene syncs its cards after an EARLIER pending scene would switch
    an ``auto`` run to flow.google.com. ``synced`` is the run's ``_BriefSyncCache``
    signature: a scene whose set is already synced sends no card request."""
    switched = False
    for scene in _pending_scenes(manifest, state):
        cards, signature = _effective_cards(manifest.instructions, scene.instructions)
        if cards and signature != synced:
            if switched:
                return True
            synced = signature
        switched = switched or _prefers_migrated(manifest, scene)
    return False


def _check_movie_instructions_host(
    client: FlowApiClient, context: MovieRunContext, flow_host: str
) -> None:
    """Refuse with exit 36 before characters or scene 1 if cards hit a migrated session."""
    require_labs_instructions(client, route="projectInitialData")
    if flow_host == "labs.google":
        return  # pinned: no scene switches the run to flow.google.com
    if client.served_route(prefer_migrated=True) in ("migrated", "blocked") and (
        _card_sync_after_switch(context.manifest, context.state, context.brief_cache.signature)
    ):
        raise FlowHostMigratedError(
            detail=(
                "gflow cannot drive instruction cards on flow.google.com yet (#639, #1812), "
                "and an earlier pending scene in this manifest would switch the session "
                "from labs.google to flow.google.com before instruction sync runs."
            ),
            remediation_hint=(
                "Remove instruction cards (put the guidance in prompt text), or set "
                "GFLOW_CLI_FLOW_HOST=labs.google if Flow still serves this account labs."
            ),
            route="projectInitialData",
            charged="no",
        )


async def _refuse_instructions_and_recover_billed(
    client: FlowApiClient, context: MovieRunContext, flow_host: str
) -> None:
    """Refuse unported instruction sync, still fetching already-billed clips missing on disk."""
    try:
        _check_movie_instructions_host(client, context, flow_host)
    except FlowHostMigratedError:
        await _fetch_billed_after_stop(client, _billed_clips_to_fetch(context), context)
        raise


def _plain_movie(manifest: MovieManifest) -> bool:
    """No characters and no instruction cards: every scene is a prompt-only clip, the
    measured headless ``movie run`` surface (#1554)."""
    return not (
        manifest.characters
        or manifest.instructions
        or any(s.characters or s.instructions for s in manifest.scenes)
    )


def _planned_routes(manifest: MovieManifest, max_credits: int | None) -> list[Route]:
    """The route of every scene, in order, decided before launch."""
    return [_planned_scene_route(manifest, scene, max_credits) for scene in manifest.scenes]


def _planned_scene_route(manifest: MovieManifest, scene: Scene, max_credits: int | None) -> Route:
    """The route a scene takes, decided before launch.

    Characters (created or attached in the Flow UI) and instruction cards need the UI; any
    other scene routes on its request.
    """
    if not _plain_movie(manifest):
        return Route.UI
    prompt = compose_prompt(manifest.style, scene, manifest.characters)
    return video_route(_scene_request(scene, prompt, max_credits=max_credits))


async def _generate_scene(
    *,
    client: FlowApiClient,
    recorder: OperationRecorder,
    scene: Scene,
    prompt: str,
    reference_entities: tuple[str, ...] = (),
    reference_entity_names: tuple[str, ...] = (),
    profile_name: str,
    profile_dir: Path,
    out_dir: Path,
    project_id: str | None = None,
    max_credits: int | None = None,
    on_accepted: Callable[[str], None] | None = None,
    on_checkpoint: GenerationCheckpointObserver | None = None,
) -> Any:
    """Generate one clip for *scene* using the pre-composed *prompt*.

    P2 fills ``reference_entities``.
    Mode is R2V when the scene names characters AND references are present;
    in P1 identity is text (no references), so character scenes still submit as
    T2V with the character description embedded in the composed prompt. P2 adds
    ``reference_entities`` which flips these scenes to R2V.
    """
    request = _scene_request(
        scene,
        prompt,
        reference_entities=reference_entities,
        reference_entity_names=reference_entity_names,
        max_credits=max_credits,
    )

    started_media_ids: list[str] = []

    def on_started(started: VideoStarted) -> None:
        started_media_ids.append(started.media_id)
        if on_accepted is not None:
            on_accepted(started.media_id)
        try:
            recorder.record_started_video(
                profile_name=profile_name,
                profile_dir=profile_dir,
                request=request,
                started=started,
            )
        except DataStoreError as exc:
            log.warning("movie.persistence_failed_on_start", error=str(exc))

    try:
        result = await client.generate_video(
            req=request,
            project_id=project_id,
            out_dir=out_dir,
            download=True,
            on_started=on_started,
            on_checkpoint=on_checkpoint,
        )
    except Exception as exc:
        if started_media_ids:
            setattr(exc, "completed_media_ids", merged_media_ids(started_media_ids, exc))  # noqa: B010
        # #341: persist the scene failure before the per-scene handler in
        # `_run_one_scene` decides continue-vs-abort.
        record_failed_operation_safe(
            recorder,
            logger=log,
            profile_name=profile_name,
            profile_dir=profile_dir,
            command=_COMMAND,
            mode=OperationKind(request.mode.value),
            exc=exc,
            request=request,
            flow_project_id=project_id,
            flow_media_ids=started_media_ids,
        )
        raise

    try:
        recorder.record_completed_video(
            profile_name=profile_name,
            _profile_dir=profile_dir,
            request=request,
            result=result,
            cloud_storage_info=(
                cloud_info_from_path(result.local_path) if result.local_path is not None else None
            ),
        )
    except DataStoreError as exc:
        log.warning("movie.persistence_failed_on_complete", error=str(exc))

    try:
        raise_if_video_failed(result, result.status.media_id)
    except FlowApiError as exc:
        # Flow took the job, so its quote counts against the run's cap.
        setattr(exc, "quoted_credits", result.quoted_credits)  # noqa: B010 - read by getattr
        raise
    return result


# ---------------------------------------------------------------------------
# Stitch preview (ffmpeg hard-concat — NOT a deliverable)
# ---------------------------------------------------------------------------


def _ffmpeg_concat(clips: list[Path], out: Path) -> None:
    """Hard-concat *clips* into *out* via the ffmpeg concat demuxer (stream copy).

    Skips with a warning if ffmpeg is not on PATH — the preview is non-essential.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        log.warning("movie.stitch_skipped_no_ffmpeg")
        _say("  [yellow]stitch skipped — ffmpeg not found on PATH.[/yellow]")
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        for c in clips:
            f.write(f"file '{c.as_posix()}'\n")
        listfile = f.name
    try:
        # ffmpeg path comes from shutil.which and all args are fixed literals —
        # no shell, no user-controlled tokens.
        subprocess.run(  # noqa: S603  # NOSONAR
            [
                ffmpeg,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                listfile,
                "-c",
                "copy",
                str(out),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    finally:
        try:
            Path(listfile).unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Post-run summary
# ---------------------------------------------------------------------------


def _print_summary(*, manifest: MovieManifest, state: MovieState) -> list[SceneState]:
    """Print delivered / billed-not-downloaded / failed scenes; return the delivered ones."""
    outcomes = scene_outcomes(manifest, state)
    delivered = [state.scenes[o.id] for o in outcomes if o.status == "ok"]
    billed = [o.media_id or "" for o in outcomes if o.status == "billed_not_downloaded"]
    failed = sum(o.status in ("failed", "not_started") for o in outcomes)
    unconfirmed = [o.id for o in outcomes if o.status == "unconfirmed"]

    total = len(manifest.scenes)
    _say(f"\n[bold green]Movie run complete:[/bold green] {len(delivered)}/{total} scenes")
    if billed:
        _say(
            f"  [yellow]{len(billed)} scene(s) billed, not downloaded[/yellow] "
            f"({', '.join(billed)}) — re-run to fetch them, no new generation; "
            "if a fetch keeps failing, check the clip in the Flow project."
        )
    if unconfirmed:
        _say(
            f"  [yellow]{len(unconfirmed)} scene(s) sent but not confirmed[/yellow] "
            f"({', '.join(unconfirmed)}) — check the Flow project; give a scene a new id to "
            "generate it again."
        )
    if failed:
        _say(f"  [yellow]{failed} scene(s) failed[/yellow] — re-run to retry.")

    if delivered:
        _say("\n  Completed clips:")
        for scene_state in delivered:
            _say(f"    {scene_state.local_path}")
    return delivered
