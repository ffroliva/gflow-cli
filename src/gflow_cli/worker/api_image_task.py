"""Run one Gemini API image task through the shared API image use case."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from gflow_cli.api.image import PARTIAL_RESULT_EXIT_CODE, ImageRef
from gflow_cli.api.video import is_media_uuid
from gflow_cli.config import get_settings
from gflow_cli.errors import ProfileLockedError
from gflow_cli.profile_lease import ProfileLease
from gflow_cli.services.api_image_generation import generate_api_images
from gflow_cli.services.image_generators.gemini import gemini_image_provider
from gflow_cli.services.movie_run import monotonic_observer
from gflow_cli.worker import codec
from gflow_cli.worker.daemon import error_payload_for

if TYPE_CHECKING:
    from gflow_cli.worker.daemon import FlowWorker
    from gflow_cli.worker.queue import QueueTask

logger = structlog.get_logger()

# A row another process settled (`gflow cancel`, startup recovery) keeps its record.
_UNSETTLED = ("processing",)
# The final write also reaches an aborted row: the SQL keeps its status and record and adds
# the saved image's id, for reconcile (#1199).
_RECORDS_ID = (*_UNSETTLED, "cancelled", "abandoned")


def task_lease(db_path: Path, task_id: str) -> ProfileLease:
    """The lease a running API image task holds; the kernel frees it if the process dies.

    Every process sharing the database shares the Gemini profile's queue rows, so startup
    recovery settles only a row whose lease it can take. The lock sits beside the database,
    whatever each process's home, and outside the reserved Gemini profile directory.
    """
    db_path = db_path.resolve()  # one lock whatever spelling each process uses
    locks = db_path.with_name(f"{db_path.name}.task-locks")
    return ProfileLease(locks / task_id, lock_dir=locks)


async def run_api_image_task(worker: FlowWorker, task: QueueTask) -> None:
    """Execute a claimed API image task without constructing a Flow client or profile lease.

    Every call goes through the Flow worker's submit gate, so a job aborted after the
    claim is never sent, and failures are recorded as the Flow worker records them. The
    task's own lease is held until its row is written, then its lock file is removed."""
    try:
        lease = task_lease(worker.db_path, task.task_id)
        if not lease.try_acquire():  # never waits: a wait would block the event loop
            raise ProfileLockedError(
                detail=f"task {task.task_id} is held by another process; nothing was sent"
            )
    except Exception as exc:  # nothing was sent: the row is failed, never left processing
        logger.exception("Task lease failed", task_id=task.task_id, exc_info=exc)
        if isinstance(exc, OSError):
            exc = ProfileLockedError(
                detail=f"task lock could not be created ({type(exc).__name__}); nothing was sent",
                charged="no",
                next_action="retry",
            )
        worker.repo.update_task_status(
            task.task_id, status="failed", error=error_payload_for(exc), only_from=_UNSETTLED
        )
        return
    try:
        await _run_leased(worker, task)
    except BaseException:
        if _settled(worker, task.task_id):  # a cancel (`gflow serve` shutdown) wrote the row
            lease.release_and_remove()
        else:  # the row may still be processing: keep its lock file
            lease.release()
        raise
    lease.release_and_remove()


def _settled(worker: FlowWorker, task_id: str) -> bool:
    try:
        row = worker.repo.get_task(task_id)
    except Exception as exc:  # never mask the exception being handled
        logger.warning("task_row_unreadable", task_id=task_id, exc_info=exc)
        return False
    return row is not None and row.status not in _UNSETTLED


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
