from __future__ import annotations

import asyncio
import os
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, cast

import click
import structlog

from gflow_cli import json_output, telemetry
from gflow_cli._cli_helpers import (
    image_visibility,
    resolve_tool_specs,
    slugify_project_name,
    ui_surface_visibility,
    video_client_visibility,
)
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.credit_cap import resolve_max_credits
from gflow_cli.api.dto import GeneratedImage, GenerationCheckpoint, ProjectInfo
from gflow_cli.api.image import (
    GenerateImageRequest,
    partial_missing_ids,
    saved_images_warnings,
)
from gflow_cli.api.submit_policy import VisibilitySetting, mark_possibly_billed
from gflow_cli.api.transports import migrated_extend
from gflow_cli.api.transports._common import migrated_route
from gflow_cli.api.video import (
    EditVideoRequest,
    GenerateVideoRequest,
    VideoResult,
    VideoStarted,
    VideoStatus,
    raise_if_video_failed,
)
from gflow_cli.api.video_extend import ExtendStarted, MigratedExtendRequest
from gflow_cli.cli_video_extend import make_migrated_extend_on_started
from gflow_cli.config import get_settings
from gflow_cli.data.models import OperationKind
from gflow_cli.data.recorder import (
    OperationRecorder,
    escalate_asset_collision,
    record_failed_operation_safe,
    record_undownloaded_images_safe,
    relocate_and_record_completed_video,
)
from gflow_cli.data.redaction import PromptMode, redact_error_detail
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.display_names import NameRuleError
from gflow_cli.error_docs import cli_docs_pointer
from gflow_cli.errors import (
    ConfigurationError,
    DataIntegrityError,
    DataStoreError,
    FlowApiError,
    GFlowError,
    TaskCancelledError,
    is_marked_uncharged,
    outcome_members,
)
from gflow_cli.movie_manifest import MovieManifest
from gflow_cli.observability import exception_message_hash
from gflow_cli.paths import (
    ensure_output_parent,
    extend_output_path,
    image_output_path,
    numbered_path,
    relocate_video_output,
    validate_output_target,
)
from gflow_cli.services.reference_uploads import generate_reusing_uploads
from gflow_cli.storage import (
    AnyPath,
    cloud_info_from_path,
    is_cloud_path,
    refuse_cloud_storage_for_local_file,
)
from gflow_cli.worker import codec
from gflow_cli.worker.queue import (
    QueueRepository,
    QueueTask,
    classify_interrupted,
    make_checkpoint_document,
    mark_interrupted,
)

logger = structlog.get_logger()


def _apply_configured_video_cap(
    request: GenerateVideoRequest, settings: Any
) -> GenerateVideoRequest:
    configured = getattr(settings, "max_credits", None)
    effective = resolve_max_credits(request.max_credits, configured)
    return replace(request, max_credits=effective) if effective != request.max_credits else request


def _check_video_out_file(payload: dict[str, Any], out_dir: Path) -> None:
    """Refuse a bad ``out_file`` before the submit, so the refusal is never billed."""
    if output_file_val := payload.get("output_file"):
        # 1, whatever the request's count: a queued video saves one clip, to PATH itself.
        validate_output_target(Path(output_file_val), 1, output_root=out_dir)


def _check_image_out_file(payload: dict[str, Any], count: int, out_dir: Path) -> None:
    """Refuse a bad ``out_file`` before submitting a queued image generation."""
    if output_file_val := payload.get("output_file"):
        validate_output_target(Path(output_file_val), count, output_root=out_dir)


def _ensure_post_gen_output_parent(target: Path, *, output_root: Path) -> None:
    """Validate ``target`` parent after generation, marking failures possibly billed (#2066)."""
    try:
        ensure_output_parent(target, output_root=output_root)
    except ConfigurationError as exc:
        exc.next_action = "reconcile"  # generated already: a rerun bills again
        mark_possibly_billed(exc)
        raise
    except OSError as exc:
        raise ConfigurationError(
            detail=f"Could not write the output file ({exc.strerror or type(exc).__name__})",
            charged="maybe",
            next_action="reconcile",
            retryable=False,
        ) from exc


def _relocate_extend_output(
    target: AnyPath | None,
    output_file: Path,
    *,
    media_id: str,
    output_root: Path,
) -> tuple[AnyPath | None, ConfigurationError | None]:
    """Move a staged queued extend clip to ``output_file`` under ``output_root`` containment.

    Keeps the staged clip and surfaces any confinement failure as a billed delivery error so
    the caller still records the completed clip in the local catalog first.
    """
    if target is None or is_cloud_path(target):
        return target, None
    staged = VideoResult(
        status=VideoStatus(media_id=media_id, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        local_path=target,
    )
    try:
        relocated = cast(
            "VideoResult", relocate_video_output(staged, output_file, output_root=output_root)
        )
    except ConfigurationError as exc:
        return target, exc
    except OSError as exc:
        delivery = ConfigurationError(
            detail=(
                "Video extend delivery failed after Flow completed generation "
                f"({type(exc).__name__})."
            ),
            charged="yes",
            next_action="reconcile",
            retryable=False,
        )
        if media_id:
            delivery.completed_media_ids = [media_id]
        try:
            delivery.clip_on_disk = Path(target).is_file()
        except OSError:
            delivery.clip_on_disk = False
        return target, delivery
    return relocated.local_path, None


def with_browser_visibility(settings: Any, visibility: VisibilitySetting | None) -> Any:
    """``settings`` with one job's ``browser_visibility`` (an MCP parameter) applied.

    The client, its launch visibility and the retry loop's relaunch all read this one
    object, as ``--browser-visibility`` makes them read the one setting on the CLI.
    """
    if visibility is None:
        return settings
    return settings.model_copy(
        update={
            "browser_visibility": visibility.value,
            "headless": visibility is VisibilitySetting.HEADLESS,
        }
    )


class QueuedToolSpecError(ValueError):
    """A queued tool spec that does not resolve; nothing was sent to Flow (#1840).

    The message never quotes the payload's own names, as the MCP refusal does not (#1831).
    """

    def __init__(self) -> None:
        super().__init__(
            "A tool, option, style or option value in this task's tool_specs is not accepted "
            "for this generation; gflow_list_tools lists the tools, options and styles."
        )


def _check_tool_specs(task: QueueTask) -> None:
    """Refuse a queued spec that does not resolve, before any client or project (#1840)."""
    if specs := tuple(task.payload.get("tool_specs") or ()):
        try:
            resolve_tool_specs(
                specs, category="image" if task.task_type in ("t2i", "i2i") else "video"
            )
        except click.UsageError:
            raise QueuedToolSpecError from None  # the usage message quotes the names


def error_payload_for(exc: Exception) -> dict[str, Any]:
    """Build the redacted problem-details error payload persisted on a failed queue row."""
    if isinstance(exc, GFlowError):
        error_payload = dict(exc.to_problem_details())
        from gflow_cli.errors import exit_code_for, is_retryable, legacy_exit_code_for

        error_payload["exit_code"] = exit_code_for(exc)
        error_payload["exit_code_legacy"] = legacy_exit_code_for(exc)
        # §6.5: same shared retry classification as CLI --json / MCP.
        error_payload["retryable"] = is_retryable(exc)
        if "status" not in error_payload:
            error_payload["status"] = 500
        # #341: the queue row persists to the same DB as the redacted
        # operations row — scrub its detail with the same rules.
        if "detail" in error_payload:
            error_payload["detail"] = redact_error_detail(str(error_payload["detail"]))
        return error_payload
    if isinstance(exc, NameRuleError):  # #1808: queued input the rule refuses, not a crash
        problem = json_output.preflight_payload(
            str(exc), kind="bad-parameter", cls="NameRuleError", errors=[exc.member()]
        )["error"]
        return {**problem, "status": 400, "retryable": False}
    if isinstance(exc, QueuedToolSpecError):
        member = {"field": "tools", "rule": "registered", "limit": None}  # as the MCP refusal
        problem = json_output.preflight_payload(
            str(exc), kind="bad-parameter", cls="QueuedToolSpecError", errors=[member]
        )["error"]
        return {**problem, "status": 400, "retryable": False}
    unknown_type = "https://gflow-cli.dev/errors/unknown"
    return {
        "type": unknown_type,
        "title": "Unknown Error",
        "status": 500,
        # Hash, never the raw message — it may carry tokens (#341,
        # same privacy rule as operations.error_detail).
        "detail": f"sha256:{exception_message_hash(exc)}",
        # #1343: the qualified class is safe to share and tells a Playwright
        # timeout from a builtin one, so an intermittent failure names its cause.
        "class": f"{type(exc).__module__}.{type(exc).__qualname__}",
        "exit_code": 1,
        "exit_code_legacy": 1,
        "docs": cli_docs_pointer(unknown_type),
        # #1201/#1968: "no" when a pre-submit or free-read region proved nothing left.
        **outcome_members("no" if is_marked_uncharged(exc) else "maybe", "none"),
    }


def _relocate_video_output_file(
    result: VideoResult, output_file_val: str | None, *, output_root: Path | None = None
) -> tuple[VideoResult, Exception | None]:
    """Move a downloaded video into caller-requested ``output_file`` across mounts."""
    if not (output_file_val and result.local_path and result.local_path.exists()):
        return result, None
    try:
        relocated = relocate_video_output(result, Path(output_file_val), output_root=output_root)
        return cast("VideoResult", relocated), None
    except Exception as exc:
        kept = result.local_path if result.local_path.is_file() else None
        return (
            replace(result, local_path=kept, download_error=getattr(exc, "detail", str(exc))),
            exc,
        )


def _record_and_check_video_result(  # noqa: PLR0913
    *,
    profile_name: str,
    recorder: OperationRecorder,
    profile_dir: Path,
    request: GenerateVideoRequest,
    result: VideoResult,
    delivery_error: Exception | None,
    flow_media_id: str | None,
) -> None:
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
    except Exception as exc:
        # Post-success recording must never flip a credit-spent
        # video to "failed" — warn and continue (cf. exit-code-16
        # data-store contract, on_started recorder safety).
        logger.warning("Failed to record completed video", exc_info=exc)
    if delivery_error is not None:
        raise delivery_error
    raise_if_video_failed(result, flow_media_id)


def _edit_variant_checkpoints(
    relocated: VideoResult, prompt_mode: PromptMode
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for idx, item in enumerate(relocated.variants, 1):
        entry = json_output.edit_variant_item(idx, item)
        # A checkpoint is stored, so the free-text errors follow the prompt history mode.
        for key in ("error_message", "download_error"):
            if entry.get(key):
                entry[key] = redact_error_detail(entry[key], mode=prompt_mode)
        entries.append(entry)
    return entries


def _finalize_multi_edit_checkpoint(  # noqa: PLR0913
    relocated: VideoResult,
    flow_media_id: str | None,
    record_failed_ids: set[str],
    *,
    claimant: str,
    project_id: str | None,
    result_warnings: Sequence[dict[str, Any]] = (),
    prompt_mode: PromptMode = "store",
) -> dict[str, Any]:
    delivered = [v for v in relocated.variants if v.status.succeeded and v.download_error is None]
    if not delivered:
        dl_err = next((v.download_error for v in relocated.variants if v.download_error), None)
        if dl_err is not None:
            running = ", ".join(
                v.status.media_id
                for v in relocated.variants
                if v.status.media_id and not v.status.is_terminal
            )
            still = f"; still rendering and possibly billed: {running}" if running else ""
            exc = ConfigurationError(
                detail=(
                    f"Video edit delivery failed after Flow completed generation: {dl_err}{still}"
                ),
                charged="yes",
                next_action="reconcile",
            )
            exc.completed_media_ids = [
                v.status.media_id
                for v in relocated.variants
                if v.status.succeeded and v.status.media_id
            ]
            raise exc
        if any(not v.status.is_terminal for v in relocated.variants):
            err = FlowApiError(
                detail=(
                    "Video edit timed out before variants reached terminal status; "
                    "clips may still be rendering and billed."
                ),
                charged="maybe",
                next_action="reconcile",
                retryable=False,
                operation_id=flow_media_id or None,
            )
            err.completed_media_ids = [
                v.status.media_id for v in relocated.variants if v.status.media_id
            ]
            raise err
        raise_if_video_failed(relocated, flow_media_id)
        return make_checkpoint_document(
            claimant=claimant,
            phase="completed",
            may_have_spent=True,
            project_id=project_id,
            result_warnings=result_warnings,
        )
    return make_checkpoint_document(
        claimant=claimant,
        phase="completed",
        may_have_spent=True,
        project_id=project_id,
        media_ids=tuple(v.status.media_id for v in relocated.variants if v.status.media_id),
        workflow_ids=tuple(
            dict.fromkeys(v.workflow_id for v in relocated.variants if v.workflow_id)
        ),
        missing_media_ids=tuple(
            v.status.media_id
            for v in relocated.variants
            if v.status.media_id
            and (
                not v.status.succeeded
                or v.download_error is not None
                or v.local_path is None
                or v.status.media_id in record_failed_ids
            )
        ),
        variant_results=_edit_variant_checkpoints(relocated, prompt_mode),
        result_warnings=result_warnings,
    )


def _unpack_clip_outcome(
    outcome: str | None | tuple[str, dict[str, Any] | None],
) -> tuple[str | None, dict[str, Any] | None]:
    return outcome if isinstance(outcome, tuple) else (outcome, None)


def _finish_edit_result(  # noqa: PLR0913
    *,
    profile_name: str,
    recorder: OperationRecorder,
    profile_dir: Path,
    request: EditVideoRequest,
    result: VideoResult,
    output_file_val: str | None,
    claimant: str,
    project_id: str | None,
    result_warnings: Sequence[dict[str, Any]] = (),
    prompt_mode: PromptMode = "store",
    output_root: Path | None = None,
) -> tuple[str, dict[str, Any] | None]:
    record_failed_ids: set[str] = set()

    def on_record_error(exc: DataStoreError, item: VideoResult) -> None:
        logger.warning("Failed to record completed video edit", exc_info=exc)
        if item.status.media_id:
            record_failed_ids.add(item.status.media_id)

    output_file = Path(output_file_val) if output_file_val else None
    relocated = relocate_and_record_completed_video(
        recorder,
        profile_name=profile_name,
        profile_dir=profile_dir,
        request=request,
        result=result,
        output_file=output_file,
        on_error=on_record_error,
        cloud_info_fn=cloud_info_from_path,
        output_root=output_root,
    )
    flow_media_id = relocated.status.media_id
    if relocated.variants:
        doc = _finalize_multi_edit_checkpoint(
            relocated,
            flow_media_id,
            record_failed_ids,
            claimant=claimant,
            project_id=project_id,
            result_warnings=result_warnings,
            prompt_mode=prompt_mode,
        )
        return flow_media_id, doc
    raise_if_video_failed(relocated, flow_media_id)
    return flow_media_id, None


async def run_counted(job: Awaitable[None]) -> None:
    """Run one queued job in its own telemetry scope, then count the browser facts it
    observed, even when it fails (#1326)."""
    run = telemetry.begin_run()
    try:
        await job
    finally:
        try:  # telemetry must never replace a job's outcome, billed or not
            await asyncio.to_thread(telemetry.flush_run_facts, "mcp")
        except Exception:  # noqa: BLE001
            pass
        telemetry.end_run(run)


class FlowWorker:
    def __init__(self, profile_name: str, db_path: str):
        self.profile_name = profile_name
        self.db_path = Path(db_path)
        self.db = DataStore.open(self.db_path)
        self.repo = QueueRepository(self.db)
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def close(self) -> None:
        self.db.close()

    async def start(self) -> None:
        logger.info("Starting FlowWorker", profile_name=self.profile_name)
        claimant = f"worker:{self.profile_name}:{os.getpid()}"
        while not self._stop:
            try:
                # Atomic claim (C3/C4) + per-task lease (#2050): holds the
                # lock from inside BEGIN IMMEDIATE until the task settles, so
                # startup recovery in another process leaves live jobs alone.
                with self.repo.hold_next_pending(self.profile_name, claimant) as task:
                    if task:
                        await self.run_task(task)
                        continue
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                # Cooperative cancellation: log, then re-raise so the framework
                # (and the daemon lifespan awaiting this task) sees the worker
                # has acknowledged the cancellation and is stopping.
                logger.info("FlowWorker loop cancelled", profile_name=self.profile_name)
                raise
            except Exception as exc:
                logger.exception(
                    "Error in FlowWorker loop", profile_name=self.profile_name, exc_info=exc
                )
                await asyncio.sleep(5)

    async def run_task(self, task: QueueTask) -> None:
        """Run one claimed task and count the browser facts it observed (#1326)."""
        if task.payload.get("provider") == "gemini":
            from gflow_cli.worker.api_image_task import run_api_image_task

            job = run_api_image_task(self, task)
        else:
            job = self.process_task(task)
        await run_counted(job)

    def _complete_image_task(
        self,
        task_id: str,
        *,
        flow_media_id: str | None,
        recorded_op_id: str,
        images: list[GeneratedImage],
        save_checkpoint: Callable[..., None],
        saved_count: int,
        result_warnings: list[dict[str, Any]],
    ) -> None:
        save_checkpoint(
            "completed",
            may_have_spent=True,
            media_ids=tuple(img.media_name for img in images),
            workflow_ids=tuple(img.workflow_id for img in images if img.workflow_id),
            catalog_operation_id=recorded_op_id,
            missing_media_ids=tuple(img.media_name for img in images[saved_count:]),
            result_warnings=result_warnings,
        )
        self.repo.update_task_status(
            task_id,
            status="completed",
            flow_media_id=flow_media_id,
        )
        logger.info("Task completed successfully", task_id=task_id, flow_media_id=flow_media_id)

    async def process_task(self, task: QueueTask) -> None:
        """Execute an ALREADY-CLAIMED (processing) task.

        The pending -> processing transition belongs to the atomic claim
        (``QueueRepository.hold_next_pending`` / ``hold_task``), never to
        this method — that is what stops the MCP direct-exec path and the
        daemon poll loop from both running the same row. ``task.decoded``
        (when the caller went through a claim) carries the request validated
        at claim time, so the payload mapping is not re-derived here.
        """
        # Per-task correlation rebind: the process-wide CLI binding would give
        # every task's IncidentRecorder the same correlation id (colliding
        # incident ids across tasks with one failure fingerprint). Tasks run
        # strictly sequentially in this loop, so the cross-task-leakage concern
        # that keeps binding out of concurrent async tasks (spec C6) does not
        # apply; the sanitized task id makes bundles joinable to queue rows.
        safe_task_id = re.sub(r"[^A-Za-z0-9_-]", "-", task.task_id)[:40] or "task"
        structlog.contextvars.bind_contextvars(
            correlation_id=f"wk-{safe_task_id}",
            cli_command=f"worker {task.task_type}",
        )
        logger.info(
            "Processing task",
            task_id=task.task_id,
            task_type=task.task_type,
            profile_name=self.profile_name,
        )

        claimant = task.claimant or f"worker:{self.profile_name}:{os.getpid()}"
        # Mutable holder so the observer sees the project id once it is resolved —
        # an image task may auto-create its Flow project inside the client block.
        checkpoint_project_id: list[str | None] = [task.payload.get("project_id")]
        pre_submit_warnings: list[dict[str, str]] = []

        def save_checkpoint(
            phase: str,
            *,
            may_have_spent: bool,
            operation_id: str | None = None,
            media_ids: tuple[str, ...] = (),
            workflow_ids: tuple[str, ...] = (),
            catalog_operation_id: str | None = None,
            missing_media_ids: tuple[str, ...] = (),
            result_warnings: list[dict[str, Any]] | None = None,
        ) -> None:
            # Observer-exception policy (C1 deferred decision): a checkpoint-persist
            # failure MUST NOT abort a generation already in flight — that would
            # waste a submit. Log and continue. Every write routes through
            # update_checkpoint -> make_checkpoint_document (the redaction allow-list).
            try:
                self.repo.update_checkpoint(
                    task.task_id,
                    claimant=claimant,
                    phase=phase,
                    may_have_spent=may_have_spent,
                    project_id=checkpoint_project_id[0],
                    operation_id=operation_id,
                    media_ids=media_ids,
                    workflow_ids=workflow_ids,
                    catalog_operation_id=catalog_operation_id,
                    missing_media_ids=missing_media_ids,
                    result_warnings=[*(result_warnings or ()), *pre_submit_warnings],
                )
            except Exception as exc:
                logger.warning(
                    "checkpoint_persist_failed",
                    task_id=task.task_id,
                    phase=phase,
                    exc_info=exc,
                )

        def _save_pre_submit_warnings() -> None:
            """Keep these warnings even if the task fails before submitting."""
            if pre_submit_warnings:
                save_checkpoint("claimed", may_have_spent=False)

        def _use_created_project(project: ProjectInfo) -> str:
            checkpoint_project_id[0] = project.project_id
            pre_submit_warnings.extend(project.title_warnings())
            _save_pre_submit_warnings()
            return project.project_id

        observe_checkpoint = self.checkpoint_observer(
            task.task_id,
            claimant,
            checkpoint_project_id,
            save_checkpoint,
            result_warnings=pre_submit_warnings,
        )

        # Pre-submit checkpoint: nothing spent yet. A crash/cancel before the
        # observer fires classifies as a safe failure (queue.classify_interrupted).
        save_checkpoint("claimed", may_have_spent=False)

        settings = with_browser_visibility(get_settings(), codec.browser_visibility(task.payload))
        profile_dir = settings.profile_subdir(task.profile_name)
        transport = task.payload.get("transport", settings.transport)
        out_dir = (
            Path(task.payload["out_dir"]) if "out_dir" in task.payload else settings.output_dir
        )

        # #341: bound before the try so the failure funnel below can persist a
        # FAILED operation with whatever context was reached before the raise.
        req: (
            GenerateImageRequest
            | GenerateVideoRequest
            | MigratedExtendRequest
            | EditVideoRequest
            | codec.MovieTaskRequest
            | None
        ) = None
        recorder: OperationRecorder | None = None
        started_media_ids: list[str] = []
        # The request a clip task actually built (after a prompt tool), for its failure row.
        built_requests: list[Any] = []

        try:
            _check_tool_specs(task)
            if task.task_type in ("t2i", "i2i"):
                req = (
                    cast("GenerateImageRequest", task.decoded.request)
                    if task.decoded is not None
                    else self._build_image_request(task.payload)
                )
                count = task.payload.get("count", 1)
                project_id = task.payload.get("project_id")

                recorder = OperationRecorder(
                    DataRepository(self.db), prompt_mode=settings.history_prompts
                )
                _check_image_out_file(task.payload, count, out_dir)
                try:
                    async with FlowApiClient(
                        profile_dir=profile_dir,
                        visibility=image_visibility(
                            settings, req, project_id=project_id, transport=transport
                        ),
                        transport=transport,
                        out_dir=out_dir,
                        # Reuse the cached settings: a bare Settings() in the client
                        # would re-read .env files live per task and could disagree
                        # with the task parameters derived from get_settings().
                        settings=settings,
                    ) as client:
                        # `project_name` is the key both producers write (mcp/tools.py and
                        # the CLI); this read was `project_title`, which nothing has ever
                        # written, so every agent-supplied name was silently dropped (#628).
                        project_title = task.payload.get("project_name", "gflow-cli images")
                        project_created = not project_id
                        if project_id:
                            project_flow_id = project_id
                            project = ProjectInfo(project_id=project_id, title=project_title)
                        else:
                            project = await client.create_project(title=project_title)
                            project_flow_id = _use_created_project(project)

                        # Resolve @-mentions and expand --tool specs (shared helper).
                        from gflow_cli.services.mentions import resolve_and_apply

                        req = await resolve_and_apply(
                            client,
                            req,
                            path="image",
                            project_id=project_flow_id,
                            tool_specs=tuple(task.payload.get("tool_specs", ())),
                            quiet=True,
                            warning_sink=pre_submit_warnings,
                        )
                        _save_pre_submit_warnings()

                        async def _generate(request: GenerateImageRequest) -> list[GeneratedImage]:
                            if count == 1:
                                img = await client.generate_image(
                                    project_id=project_flow_id,
                                    req=request,
                                    on_checkpoint=observe_checkpoint,
                                )
                                return [img]
                            return await client.generate_images_batch(
                                project_id=project_flow_id,
                                req=request,
                                count=count,
                                on_checkpoint=observe_checkpoint,
                            )

                        local_refs = req.ref_paths  # #1534: an uploaded ref keeps no local path
                        # #772: a local ref goes into the project once; later tasks mention it.
                        images, req = await generate_reusing_uploads(
                            client,
                            req,
                            recorder=recorder,
                            profile_name=self.profile_name,
                            profile_dir=profile_dir,
                            project=project,
                            generate=_generate,
                        )

                        recorder.verify_media_attribution(
                            profile_name=self.profile_name, images=images
                        )

                        flow_media_id = images[0].media_name if images else None

                        output_file_val = task.payload.get("output_file")
                        output_file = Path(output_file_val) if output_file_val else None

                        input_media_ids = [r.name for r in req.refs] if hasattr(req, "refs") else []
                        saved_paths: list[Path] = []
                        try:
                            for i, img in enumerate(images, start=1):
                                if output_file is not None:
                                    # #1489: numbered whenever several were asked for
                                    if req.count == 1:
                                        target = output_file
                                    else:
                                        target = numbered_path(output_file, i)
                                    _ensure_post_gen_output_parent(target, output_root=out_dir)
                                else:
                                    target = image_output_path(
                                        settings.output_dir, job_id=img.media_name, index=i
                                    )
                                saved = await client.download_image(
                                    img,
                                    target,
                                    **({"output_root": out_dir} if output_file is not None else {}),
                                )
                                saved_paths.append(saved)
                        except BaseException as exc:
                            # #1477: some files saved -> a partial result; the task completes.
                            if partial_missing_ids(images, saved_paths, exc) is None:
                                # #1035: Flow generated these; only the local copy
                                # failed. The failure funnel below turns this STARTED
                                # row FAILED and puts the first id on the task row.
                                started_media_ids.extend(
                                    record_undownloaded_images_safe(
                                        recorder,
                                        logger=logger,
                                        profile_name=self.profile_name,
                                        profile_dir=profile_dir,
                                        project=project,
                                        project_created=project_created,
                                        request=req,
                                        images=images,
                                        saved_paths=saved_paths,
                                        input_media_ids=input_media_ids,
                                        operation_kind=task.task_type,
                                    )
                                )
                                raise

                        try:
                            recorded_op_id = recorder.record_generated_images(
                                profile_name=self.profile_name,
                                profile_dir=profile_dir,
                                project=project,
                                project_created=project_created,
                                request=req,
                                images=images,
                                saved_paths=saved_paths,
                                input_media_ids=input_media_ids,
                                operation_kind=task.task_type,
                                cloud_storage_infos=[cloud_info_from_path(p) for p in saved_paths],
                            )
                        except DataStoreError as exc:
                            # Collision escalation (issue #281/#282, consolidated):
                            # delegates the route-scoped escalation decision to the
                            # shared helper — a DataIntegrityError whose route is the
                            # asset-collision constraint raises MediaAttributionError
                            # (a more specific failure than the original exc); any
                            # other DataIntegrityError, or a plain DataStoreError,
                            # returns normally from the helper and falls through to
                            # the bare `raise` below, re-raising the ORIGINAL
                            # exception unchanged. Unlike cli_image.py/image_batch.py
                            # there is no silent warn-and-continue here — the worker
                            # always fails the task on any record_generated_images
                            # exception (see escalate_asset_collision's docstring for
                            # the route-scoping rationale, shared with the other two
                            # call sites: cli_image._record_generated_images_safe /
                            # image_batch._try_record_images).
                            if isinstance(exc, DataIntegrityError):
                                escalate_asset_collision(
                                    exc, images=images, saved_paths=saved_paths
                                )
                            raise
                        result_warnings = saved_images_warnings(
                            req, images, saved_paths, local_refs
                        )
                except Exception as exc:
                    logger.warning("Failed during image generation or recording", exc_info=exc)
                    raise

                self._complete_image_task(
                    task.task_id,
                    flow_media_id=flow_media_id,
                    recorded_op_id=recorded_op_id,
                    images=images,
                    save_checkpoint=save_checkpoint,
                    saved_count=len(saved_paths),
                    result_warnings=result_warnings,
                )

            elif task.task_type in ("t2v", "i2v", "r2v"):
                # The configured cap is resolved once, before the route: a capped job takes
                # the UI route, headless only for an explicit measured key (#1554).
                req = _apply_configured_video_cap(
                    cast("GenerateVideoRequest", task.decoded.request)
                    if task.decoded is not None
                    else self._build_video_request(task.payload),
                    settings,
                )
                project_id = task.payload.get("project_id")

                # Non-optional alias for the closure below (`recorder` is
                # declared Optional at method scope for the #341 failure funnel).
                video_recorder = recorder = OperationRecorder(
                    DataRepository(self.db), prompt_mode=settings.history_prompts
                )
                _check_video_out_file(task.payload, out_dir)  # after both, so it is recorded
                visibility = await video_client_visibility(
                    settings,
                    profile_dir,
                    request=req,
                    transport=transport,
                )
                try:
                    async with FlowApiClient(
                        profile_dir=profile_dir,
                        visibility=visibility,
                        transport=transport,
                        out_dir=out_dir,
                        settings=settings,  # same rationale as the image path above
                    ) as client:
                        # #864: as `gflow video t2v --project-name` does. Without a
                        # name, client.generate_video creates the project itself.
                        project_name = task.payload.get("project_name")
                        if project_id is None and project_name:
                            created = await client.create_project(title=project_name)
                            project_id = _use_created_project(created)
                        # Resolve @-mentions and expand --tool specs (shared helper).
                        from gflow_cli.services.mentions import resolve_and_apply

                        req = await resolve_and_apply(
                            client,
                            req,
                            path="video",
                            project_id=project_id,
                            tool_specs=tuple(task.payload.get("tool_specs", ())),
                            quiet=True,
                            warning_sink=pre_submit_warnings,
                        )
                        _save_pre_submit_warnings()

                        def on_started(started: VideoStarted) -> None:
                            started_media_ids.append(started.media_id)
                            try:
                                video_recorder.record_started_video(
                                    profile_name=self.profile_name,
                                    profile_dir=profile_dir,
                                    request=req,
                                    started=started,
                                )
                            except Exception as exc:
                                logger.warning("Failed to record started video", exc_info=exc)

                        result = await client.generate_video(
                            req=req,
                            project_id=project_id,
                            out_dir=out_dir,
                            download=True,
                            on_started=on_started,
                            on_checkpoint=observe_checkpoint,
                        )
                        flow_media_id = result.status.media_id
                        result, delivery_error = _relocate_video_output_file(
                            result, task.payload.get("output_file"), output_root=out_dir
                        )

                    _record_and_check_video_result(
                        profile_name=self.profile_name,
                        recorder=recorder,
                        profile_dir=profile_dir,
                        request=req,
                        result=result,
                        delivery_error=delivery_error,
                        flow_media_id=flow_media_id,
                    )
                except Exception as exc:
                    logger.warning("Failed during video generation or recording", exc_info=exc)
                    raise

                self.repo.update_task_status(
                    task.task_id,
                    status="completed",
                    flow_media_id=flow_media_id,
                )
                logger.info(
                    "Task completed successfully", task_id=task.task_id, flow_media_id=flow_media_id
                )

            elif task.task_type in ("extend", "edit", "movie"):
                # Kept for the failure record below: the edit's prompt and model.
                req = task.decoded.request if task.decoded is not None else None
                run_clip_task = {
                    "extend": partial(
                        self._run_video_extend_task,
                        use_created_project=_use_created_project,
                    ),
                    "edit": partial(
                        self._run_video_edit_task,
                        built_requests=built_requests,
                        pre_submit_warnings=pre_submit_warnings,
                        save_pre_submit_warnings=_save_pre_submit_warnings,
                        use_created_project=_use_created_project,
                    ),
                    "movie": self._run_movie_task,
                }[task.task_type]
                recorder = OperationRecorder(
                    DataRepository(self.db), prompt_mode=settings.history_prompts
                )
                flow_media_id, final_checkpoint = _unpack_clip_outcome(
                    await run_clip_task(
                        task=task,
                        recorder=recorder,
                        profile_dir=profile_dir,
                        transport=transport,
                        out_dir=out_dir,
                        settings=settings,
                        checkpoint_project_id=checkpoint_project_id,
                        started_media_ids=started_media_ids,
                        observe_checkpoint=observe_checkpoint,
                    )
                )
                self.repo.update_task_status(
                    task.task_id,
                    status="completed",
                    flow_media_id=flow_media_id,
                    checkpoint=final_checkpoint,
                )
                logger.info(
                    "Task completed successfully", task_id=task.task_id, flow_media_id=flow_media_id
                )
            else:
                raise ValueError(f"Unknown task type: {task.task_type}")

        except asyncio.CancelledError:
            # Cooperative cancellation: persist a truthful terminal state from the
            # checkpoint reached (pre-submit -> failed; after submit_attempted ->
            # indeterminate — a submitted task is NEVER silently failed and NEVER
            # resubmitted), then re-raise so the poll loop / lifespan sees the ack.
            self.settle_cancelled(task.task_id)
            raise

        except Exception as exc:
            logger.exception(
                "Task execution failed",
                task_id=task.task_id,
                task_type=task.task_type,
                exc_info=exc,
            )

            error_payload = error_payload_for(exc)
            failed_req = next(reversed(built_requests), req)

            # #341: mirror the queue's failure record into the operations table
            # (single authoritative failure history). Skipped for unknown task
            # types — they never reached a generation.
            try:
                op_kind: OperationKind | None = OperationKind(task.task_type)
            except ValueError:
                op_kind = None
            if op_kind is not None:
                # Prefer the mode the STARTED row was written with (the built
                # request's mode) over task_type — they can disagree when the
                # payload omits 'mode', and the STARTED-row lookup filters on it.
                if isinstance(failed_req, GenerateVideoRequest):
                    op_kind = OperationKind(failed_req.mode.value)
                record_failed_operation_safe(
                    recorder,
                    logger=logger,
                    profile_name=self.profile_name,
                    profile_dir=profile_dir,
                    command=f"worker {task.task_type}",
                    mode=op_kind,
                    exc=exc,
                    request=failed_req
                    if isinstance(
                        failed_req,
                        (GenerateImageRequest, GenerateVideoRequest, EditVideoRequest),
                    )
                    else None,
                    flow_project_id=checkpoint_project_id[0],
                    flow_media_ids=started_media_ids,
                )

            self.repo.update_task_status(
                task.task_id,
                status=self.failure_status(task.task_id, exc, error_payload),
                error=error_payload,
                # #895: a generation can finish, and bill, and then lose its download.
                # The media id is the only handle an agent has on that clip, and the
                # success branch already records it (see `status="completed"` above) --
                # omitting it here left the failed row's `flow_media_id` NULL, so the
                # agent's only copy was a UUID buried in English inside
                # `remediation_hint`. `update_task_status` COALESCEs, so a task that
                # failed before any media id existed still writes NULL, as before.
                flow_media_id=started_media_ids[0] if started_media_ids else None,
                # The submit gate stopped it: whoever settled the row (an abort, or startup
                # recovery in another process) already wrote its record. Keep that record.
                only_from=("processing",) if isinstance(exc, TaskCancelledError) else (),
            )

    def settle_cancelled(self, task_id: str, only_from: tuple[str, ...] = ()) -> None:
        """Record a cancelled job's truthful state from the checkpoint it reached.

        Same observer-exception policy as save_checkpoint: a DB failure here must never
        replace the cancellation being handled, so it is logged and the caller re-raises."""
        try:
            status = mark_interrupted(
                self.repo, task_id, self.repo.read_checkpoint(task_id), "cancelled", only_from
            )
            logger.info("task_cancelled", task_id=task_id, status=status)
        except Exception as exc:
            logger.warning("cancel_state_persist_failed", task_id=task_id, exc_info=exc)

    def failure_status(self, task_id: str, exc: Exception, error: dict[str, Any]) -> str:
        """``failed`` or ``indeterminate`` for a job that raised (#1347).

        A gflow error already states, from its raise site, whether anything was sent
        (#1320), so its job stays ``failed`` with that record. For an unexpected exception
        the checkpoint decides, as for a cancelled job, even over its pre-submit mark
        (#1968): past the submit
        Flow may have billed it, and ``error`` then says reconcile, never retry. An
        unreadable checkpoint is treated as past the submit."""
        if isinstance(exc, (GFlowError, QueuedToolSpecError)):  # raised before any request
            return "failed"
        try:
            status = classify_interrupted(self.repo.read_checkpoint(task_id))
        except Exception as read_exc:  # noqa: BLE001 - a DB fault must not mask the failure
            logger.warning("failure_checkpoint_unreadable", task_id=task_id, exc_info=read_exc)
            status = "indeterminate"
        if status == "indeterminate":
            error.update(outcome_members("maybe", "reconcile"))
        return status

    def checkpoint_observer(
        self,
        task_id: str,
        claimant: str,
        project_id: list[str | None],
        save_checkpoint: Callable[..., None],
        *,
        result_warnings: Sequence[dict[str, Any]] = (),
    ) -> Callable[[GenerationCheckpoint], None]:
        """The generation observer: the #1198 submit gate, then the checkpoint write."""

        def observe_checkpoint(cp: GenerationCheckpoint) -> None:
            # Any emitted phase is at/after submit_attempted (C1 emits it right
            # before the credit gesture), so may_have_spent is always True here,
            # EXCEPT submit_refused which resets the checkpoint to claimed (not charged).
            if cp.phase == "submit_refused":
                save_checkpoint("claimed", may_have_spent=False)
                return
            if cp.phase == "submit_attempted":
                # #1198 submit gate: a `gflow cancel` / `tasks/cancel` that landed while
                # this job was claimed stops it here, before anything is sent to Flow.
                # Unlike save_checkpoint, a DB fault here stops the job: nothing is sent yet,
                # and going on could bill a job `gflow cancel` already reported `charged: no`.
                try:
                    go = self.repo.checkpoint_before_submit(
                        task_id,
                        claimant=claimant,
                        phase=cp.phase,
                        may_have_spent=True,
                        project_id=project_id[0],
                        # Media an earlier call made (a movie scene, a Gemini image) stays.
                        media_ids=cp.media_ids,
                        result_warnings=result_warnings,
                    )
                except Exception as exc:
                    logger.warning("submit_gate_failed", task_id=task_id, exc_info=exc)
                    raise DataStoreError(
                        detail="Could not check the job before submitting it; nothing was sent.",
                        route="worker.submit_gate",
                        charged="no",
                        next_action="retry",
                        remediation_hint="Nothing was sent. Run the job again.",
                    ) from exc
                else:
                    if not go:
                        raise TaskCancelledError(detail="Aborted by gflow before it was submitted.")
                    return  # the gate wrote the checkpoint
            save_checkpoint(
                cp.phase,
                may_have_spent=True,
                operation_id=cp.operation_id,
                media_ids=cp.media_ids,
                workflow_ids=cp.workflow_ids,
            )

        return observe_checkpoint

    def _build_image_request(self, payload: dict[str, Any]) -> GenerateImageRequest:
        # Delegates to the codec (Task C2) — the single mapping from a queue
        # payload dict to GenerateImageRequest, shared with decode_payload's
        # pre-flight validation so the two can never drift apart.
        return codec.build_image_request(payload)

    def _build_video_request(self, payload: dict[str, Any]) -> GenerateVideoRequest:
        # Delegates to the codec (Task C2) — see _build_image_request.
        return codec.build_video_request(payload)

    async def _run_movie_task(  # noqa: PLR0913
        self,
        *,
        task: QueueTask,
        recorder: OperationRecorder,
        profile_dir: Path,
        transport: str,
        out_dir: Path,
        settings: Any,
        checkpoint_project_id: list[str | None],
        started_media_ids: list[str],
        observe_checkpoint: Callable[[GenerationCheckpoint], None],
    ) -> str | None:
        """#1459: a whole movie manifest as one task. Its state file is the resume point;
        every scene's submit goes through this task's gate and checkpoint."""
        del recorder, transport  # the run opens its own recorder and Flow client
        from gflow_cli.services.movie_run import (  # noqa: PLC0415 - cycle
            mcp_refusal,
            monotonic_observer,
            run_manifest,
        )

        req = task.decoded.request if task.decoded is not None else None
        if not isinstance(req, codec.MovieTaskRequest):
            req = codec.build_movie_request(task.payload)
        checkpoint_project_id[0] = MovieManifest.from_toml_path(req.manifest_path).project
        result = await run_manifest(
            req.manifest_path,
            out_dir=out_dir,
            profile_name=task.profile_name,
            profile_dir=profile_dir,
            max_credits=req.max_credits,
            fail_fast=req.fail_fast,
            owner=task.task_id,
            settings=settings,
            on_checkpoint=monotonic_observer(observe_checkpoint),
            # The tool checked this manifest; the file may have changed since it was queued.
            check=lambda manifest: mcp_refusal(manifest, settings.flow_host),
        )
        started_media_ids.extend(s.media_id for s in result.scenes if s.media_id)
        return started_media_ids[0] if started_media_ids else None

    async def _run_video_extend_task(  # noqa: PLR0913
        self,
        *,
        task: QueueTask,
        recorder: OperationRecorder,
        profile_dir: Path,
        transport: str,
        out_dir: Path,
        settings: Any,
        checkpoint_project_id: list[str | None],
        started_media_ids: list[str],
        observe_checkpoint: Callable[[GenerationCheckpoint], None],
        use_created_project: Callable[[ProjectInfo], str],
    ) -> str:
        req = (
            cast("MigratedExtendRequest", task.decoded.request)
            if task.decoded is not None
            else codec.build_video_extend_request(task.payload)
        )
        project_id = task.payload.get("project_id")
        project_name = task.payload.get("project_name")
        effective_cap = resolve_max_credits(req.max_credits, getattr(settings, "max_credits", None))
        # Before the project: a refused host or input leaves no empty project behind.
        migrated_extend.require_migrated_host(
            migrated_route(None, getattr(settings, "flow_host", "auto"), prefer_migrated=True)
        )
        await migrated_extend.validate_extend_inputs(
            media_id=req.source_media_id,
            source_video=req.source_video,
            duration=req.duration,
            reference_images=req.reference_images,
            max_credits=effective_cap,
        )
        path_key = req.source_media_id or (
            req.source_video.stem if req.source_video is not None else "extend"
        )
        output_file_val = task.payload.get("output_file")
        if output_file_val:
            refuse_cloud_storage_for_local_file(
                getattr(settings, "storage_uri", None), "output_file"
            )
        cloud_only = bool(getattr(settings, "storage_uri", None)) and not output_file_val
        # Keep staging basenames short and task-scoped when relocating to output_file (#2066).
        staging_key = f"extend-{uuid.uuid4().hex[:12]}" if output_file_val else path_key
        out_path = extend_output_path(out_dir, media_id=staging_key)
        extend_root: Path | None = None if cloud_only else out_dir
        if extend_root is not None:
            ensure_output_parent(out_path, output_root=extend_root)
        if output_file_val:
            ensure_output_parent(Path(output_file_val), output_root=out_dir)

        visibility = ui_surface_visibility(settings, "video extend", transport=transport)
        async with FlowApiClient(
            profile_dir=profile_dir,
            transport=transport,
            out_dir=out_dir,
            settings=settings,
            visibility=visibility,
        ) as client:
            if project_id is None:
                project_id = use_created_project(
                    await client.create_project(
                        title=project_name or slugify_project_name(req.prompt)
                    )
                )
            checkpoint_project_id[0] = project_id
            resolved_project = str(project_id)

            record_started = make_migrated_extend_on_started(
                profile_name=self.profile_name,
                profile_dir=profile_dir,
                project_id=resolved_project,
                source_media_id=req.source_media_id,
                aspect=req.aspect,
                as_json=True,
                recorder=recorder,
            )

            def on_started(started: ExtendStarted, page_aspect: str | None) -> None:
                started_media_ids.append(started.media_id)
                record_started(started, page_aspect)

            outcome, target = await client.extend_video_migrated(
                media_id=req.source_media_id,
                source_video=req.source_video,
                project_id=resolved_project,
                prompt=req.prompt,
                aspect=req.aspect,
                duration=req.duration,
                reference_images=req.reference_images,
                max_credits=effective_cap,
                out_path=out_path,
                output_root=extend_root,
                on_started=on_started,
                on_checkpoint=observe_checkpoint,
            )

        delivery_error: ConfigurationError | None = None
        if target is not None and output_file_val:
            target, delivery_error = _relocate_extend_output(
                target,
                Path(output_file_val),
                media_id=outcome.record.media_id,
                output_root=out_dir,
            )

        try:
            recorder.record_migrated_extend(
                target,
                profile_name=self.profile_name,
                profile_dir=profile_dir,
                media_id=outcome.source_media_id or req.source_media_id or outcome.record.media_id,
                project_id=resolved_project,
                outcome=outcome,
                visibility=visibility.value,
            )
        except DataStoreError as exc:  # the catalog never fails a paid run
            logger.warning("Failed to record video extend", exc_info=exc)
        if delivery_error is not None:
            raise delivery_error
        if target is None:
            raise FlowApiError(
                f"Video extend failed: {outcome.record.failure_message}",
                next_action="reconcile",
                operation_id=outcome.record.media_id or None,
                remediation_hint=(
                    "Flow took this extend job and did not finish downloading it, so it may "
                    "have charged for it. Check the project on Flow before running it again."
                ),
            )
        return outcome.record.media_id

    async def _run_video_edit_task(  # noqa: PLR0913
        self,
        *,
        task: QueueTask,
        recorder: OperationRecorder,
        profile_dir: Path,
        transport: str,
        out_dir: Path,
        settings: Any,
        checkpoint_project_id: list[str | None],
        started_media_ids: list[str],
        observe_checkpoint: Callable[[GenerationCheckpoint], None],
        built_requests: list[Any],
        pre_submit_warnings: list[dict[str, str]],
        save_pre_submit_warnings: Callable[[], None],
        use_created_project: Callable[[ProjectInfo], str],
    ) -> tuple[str, dict[str, Any] | None]:
        from gflow_cli._cli_helpers import apply_tool_option  # noqa: PLC0415
        from gflow_cli.api.transports.migrated_video_edit import (  # noqa: PLC0415
            validate_edit_inputs,
        )

        req = (
            cast("EditVideoRequest", task.decoded.request)
            if task.decoded is not None
            else codec.build_video_edit_request(task.payload)
        )
        req = replace(
            req,
            max_credits=resolve_max_credits(
                req.max_credits, getattr(settings, "max_credits", None)
            ),
        )
        # Before the project: a refused host or input leaves no empty project behind.
        migrated_extend.require_migrated_host(
            migrated_route(None, getattr(settings, "flow_host", "auto"), prefer_migrated=True),
            feature="video edit",
        )
        await validate_edit_inputs(req)  # NOSONAR(S5655) - replace() keeps the type
        output_file_val = task.payload.get("output_file")
        if output_file_val:
            validate_output_target(Path(output_file_val), req.count, output_root=out_dir)
        tool_specs = tuple(task.payload.get("tool_specs", ()))
        if tool_specs:
            prompt_to_send, orig, applied = await asyncio.to_thread(
                apply_tool_option,
                req.prompt,
                tool_specs,
                category="video",
                quiet=True,
                warning_sink=pre_submit_warnings,
            )
            req = replace(req, prompt=prompt_to_send, original_prompt=orig, tool=applied)
            save_pre_submit_warnings()
        built_requests.append(req)

        def on_started(started: VideoStarted) -> None:
            started_media_ids.append(started.media_id)
            try:
                recorder.record_started_video(
                    profile_name=self.profile_name,
                    profile_dir=profile_dir,
                    request=req,
                    started=started,
                )
            except DataStoreError as exc:  # the catalog never fails a paid run
                logger.warning("Failed to record started video edit", exc_info=exc)

        project_id = task.payload.get("project_id")
        async with FlowApiClient(
            profile_dir=profile_dir,
            transport=transport,
            out_dir=out_dir,
            settings=settings,
        ) as client:
            if project_id is None:
                project_id = use_created_project(
                    await client.create_project(
                        title=task.payload.get("project_name") or slugify_project_name(req.prompt)
                    )
                )
            checkpoint_project_id[0] = project_id
            result = await client.edit_video(
                req=req,
                project_id=str(project_id),
                out_dir=out_dir,
                download=True,
                on_started=on_started,
                on_checkpoint=observe_checkpoint,
            )
        return _finish_edit_result(
            profile_name=self.profile_name,
            recorder=recorder,
            profile_dir=profile_dir,
            request=req,  # NOSONAR(S5655) - replace() keeps the type
            result=result,
            output_file_val=output_file_val,
            claimant=task.claimant or f"worker:{self.profile_name}:{os.getpid()}",
            project_id=checkpoint_project_id[0],
            result_warnings=pre_submit_warnings,
            prompt_mode=settings.history_prompts,
            output_root=out_dir,
        )
