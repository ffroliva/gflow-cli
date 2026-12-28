"""Run one Gemini API image task through the shared API image use case."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from gflow_cli.api.image import PARTIAL_RESULT_EXIT_CODE, ImageRef
from gflow_cli.api.video import is_media_uuid
from gflow_cli.config import get_settings
from gflow_cli.services.api_image_generation import generate_api_images
from gflow_cli.services.image_generators.gemini import gemini_image_provider
from gflow_cli.services.movie_run import monotonic_observer
from gflow_cli.worker import codec
from gflow_cli.worker.daemon import error_payload_for
from gflow_cli.worker.input_integrity import refuse_changed_inputs

if TYPE_CHECKING:
    from gflow_cli.worker.daemon import FlowWorker
    from gflow_cli.worker.queue import QueueTask

logger = structlog.get_logger()

# A row another process settled (`gflow cancel`, startup recovery) keeps its record.
_UNSETTLED = ("processing",)
# The final write also reaches an aborted row: the SQL keeps its status and record and adds
# the saved image's id, for reconcile (#1199).
_RECORDS_ID = (*_UNSETTLED, "cancelled", "abandoned")


async def run_api_image_task(worker: FlowWorker, task: QueueTask) -> None:
    """Execute a claimed API image task under the queue task lease."""
    await _run_leased(worker, task)


async def _run_leased(worker: FlowWorker, task: QueueTask) -> None:
    task_id = task.task_id
    claimant = task.claimant or f"worker:{task.profile_name}"

    def save_checkpoint(phase: str, *, may_have_spent: bool, **members: Any) -> None:
        try:  # a checkpoint write must not abort a call already billed
            worker.repo.update_checkpoint(
                task_id, claimant=claimant, phase=phase, may_have_spent=may_have_spent, **members
            )
        except Exception as exc:
            logger.warning("checkpoint_persist_failed", task_id=task_id, phase=phase, exc_info=exc)

    observe = monotonic_observer(
        worker.checkpoint_observer(task_id, claimant, [None], save_checkpoint)
    )
    save_checkpoint("claimed", may_have_spent=False)
    settings = get_settings()
    try:
        await asyncio.to_thread(refuse_changed_inputs, task.payload)
        request = codec.build_image_request(task.payload)
        # The typed order of the references; `refs` and `ref_paths` cannot carry it.
        order = task.payload.get("references")
        references = (
            [ImageRef(ref) if is_media_uuid(ref) else Path(ref) for ref in order] if order else None
        )
        output_file = task.payload.get("output_file")
        out_dir = task.payload.get("out_dir")
        outcome = await generate_api_images(
            gemini_image_provider(settings),
            request,
            count=request.count,
            out=Path(out_dir) if out_dir else None,
            output_file=Path(output_file) if output_file else None,
            settings=settings,
            command=f"worker {task.task_type}",
            observe=observe,
            references=references,
        )
    except (asyncio.CancelledError, KeyboardInterrupt):
        worker.settle_cancelled(task_id, only_from=_UNSETTLED)
        raise
    except Exception as exc:
        logger.exception("Task execution failed", task_id=task_id, exc_info=exc)
        error = error_payload_for(exc)
        status = worker.failure_status(task_id, exc, error)
        worker.repo.update_task_status(task_id, status=status, error=error, only_from=_UNSETTLED)
        return

    media_ids = tuple(image.media_name for image in outcome.images)
    flow_media_id = media_ids[0] if media_ids else None
    save_checkpoint(
        "completed",
        may_have_spent=bool(media_ids),
        media_ids=media_ids,
        result_warnings=outcome.warnings,
    )
    if outcome.error is None:
        worker.repo.update_task_status(
            task_id, status="completed", flow_media_id=flow_media_id, only_from=_RECORDS_ID
        )
        return
    error = error_payload_for(outcome.error)
    error.update(
        {
            "exit_code": PARTIAL_RESULT_EXIT_CODE,
            "exit_code_legacy": PARTIAL_RESULT_EXIT_CODE,
            "partial": True,
            "requested": outcome.requested,
            "returned": len(media_ids),
            "media_ids": list(media_ids),
            "files": [str(path) for path in outcome.saved_paths],
            "warnings": outcome.warnings,
        }
    )
    worker.repo.update_task_status(
        task_id, status="failed", flow_media_id=flow_media_id, error=error, only_from=_RECORDS_ID
    )
