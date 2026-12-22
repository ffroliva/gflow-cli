"""Settle a queued job whose outcome gflow lost, from Flow's own project listing (#1199).

One read of the job's project (``Zzl0ze``, no browser) decides it. Nothing is submitted,
nothing is downloaded, and a job is matched only by the media ids Flow returned for it. The
listing settles a job only when it proves the outcome of every one of them; a media id it does
not list proves nothing, so that job stays unknown and is never reported as uncharged.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

import structlog

from gflow_cli.api.transports.batchexecute import GenerationRecord, generation_records
from gflow_cli.config import get_settings
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    ConfigurationError,
    FlowApiError,
    GFlowError,
    TaskNotFoundError,
    WireFormatError,
)
from gflow_cli.services.catalog_sync import ProjectGone, parse_project_contents
from gflow_cli.services.image_ports import GEMINI_PROFILE, GEMINI_RECONCILE
from gflow_cli.services.project_title_sync import read_project_contents_from_flow
from gflow_cli.worker.queue import (
    SETTLEABLE_TASKS,
    QueueRepository,
    QueueTask,
    recover_task,
    settle_reconciled,
)

if TYPE_CHECKING:
    from gflow_cli.errors import Charged, NextAction

log = structlog.get_logger(__name__)

Outcome = Literal["completed", "failed", "running", "unknown"]

_IMAGE_TASKS = frozenset({"t2i", "i2i"})


@dataclass(frozen=True)
class ReconcileResult:
    """What Flow shows for one job. ``outcome`` is None for a job with nothing to settle."""

    task_id: str
    outcome: Outcome | None
    state: str
    previous_state: str
    reason: str
    changed: bool = False
    charged: Charged | None = None
    next_action: NextAction | None = None
    project_id: str | None = None
    media_ids: tuple[str, ...] = ()

    @property
    def unsettled(self) -> bool:
        return self.outcome in ("running", "unknown")

    def as_dict(self) -> dict[str, Any]:
        """The document ``gflow reconcile --json`` and ``gflow_reconcile_task`` share."""
        doc: dict[str, Any] = {
            "task_id": self.task_id,
            "outcome": self.outcome,
            "state": self.state,
            "previous_state": self.previous_state,
            "changed": self.changed,
            "reason": self.reason,
            "project_id": self.project_id,
            "media_ids": list(self.media_ids),
        }
        if self.charged is not None:
            doc["charged"] = self.charged
        if self.next_action is not None:
            doc["next_action"] = self.next_action
        return doc


async def reconcile_task(task_id: str) -> ReconcileResult:
    """Settle one job whose outcome gflow lost (:func:`_is_lost`); any other is echoed."""
    task, previous = await asyncio.to_thread(_load, task_id)
    if not _is_lost(task):
        return replace(_echo(task, previous), changed=task.status != previous)
    try:
        result = await _look_up(task)
    except GFlowError as exc:
        # The read is free, but callers take this field as the job's: "no" would invite a
        # second, charged generation.
        exc.charged = "yes" if (task.error or {}).get("charged") == "yes" else "maybe"
        raise
    return replace(
        result, previous_state=previous, changed=result.changed or task.status != previous
    )


async def _look_up(task: QueueTask) -> ReconcileResult:
    """Read the lost job's project and record the outcome it proves."""
    task_id = task.task_id
    if task.profile_name == GEMINI_PROFILE:
        raise ConfigurationError(
            detail=f"Job {task_id!r} ran on the Gemini API, which keeps no list to check.",
            route="reconcile",
            remediation_hint=GEMINI_RECONCILE,
        )
    project_id, media_ids = _handles(task)
    if project_id is None and media_ids:
        project_id = await asyncio.to_thread(_catalog_project, task.profile_name, media_ids[0])
    unknown = ReconcileResult(
        task_id=task_id,
        outcome="unknown",
        state=task.status,
        previous_state=task.status,
        reason="",
        charged="yes" if (task.error or {}).get("charged") == "yes" else "maybe",
        next_action="reconcile",
        project_id=project_id,
        media_ids=media_ids,
    )
    blocked = _cannot_look_up(task, project_id, media_ids)
    if blocked is not None or project_id is None:
        return replace(unknown, reason=blocked or "")

    settings = get_settings()
    try:
        # Not `free_read()`: it would report a failed read as `charged: no`.
        frame = await read_project_contents_from_flow(
            settings.profile_subdir(task.profile_name),
            project_id,
            wire_reads=settings.wire_reads,
        )
        outcome, reason = _judge(frame, task.task_type, media_ids)
    except ProjectGone:
        return replace(unknown, reason=f"Project {project_id} no longer exists in Flow.")
    if outcome == "running":
        return replace(unknown, outcome=outcome, reason=reason, next_action="wait")
    if outcome == "unknown":
        return replace(unknown, reason=reason)
    return await asyncio.to_thread(_settle, task, unknown, outcome, reason)


def _load(task_id: str) -> tuple[QueueTask, str]:
    """The job and the state it was found in; one whose process died is classified first."""
    with DataStore.open(get_settings().resolved_db_path()) as store:
        repo = QueueRepository(store)
        task = repo.get_task(task_id)
        previous = task.status if task is not None else ""
        if previous == "processing" and recover_task(repo, task_id) is not None:
            task = repo.get_task(task_id)
    if task is None:
        raise TaskNotFoundError(detail=f"No queued job with id {task_id!r}.")
    return task, previous


def _is_lost(task: QueueTask) -> bool:
    """Whether Flow may hold an outcome this row does not say. A poll that timed out after
    the submit is stored as ``failed`` with ``next_action: reconcile``."""
    error = task.error or {}
    if "reconciled" in error:
        return False
    return task.status in ("indeterminate", "abandoned") or (
        task.status == "failed"
        and error.get("next_action") == "reconcile"
        and error.get("charged") != "no"
    )


def _catalog_project(profile_name: str, media_id: str) -> str | None:
    """The project the catalog has for a clip whose job recorded none: a video job given no
    project lets the client create one."""
    with DataStore.open(get_settings().resolved_db_path()) as store:
        asset = DataRepository(store).get_asset_by_flow_media_id(profile_name, media_id)
    return asset.flow_project_id if asset is not None else None


def _echo(task: QueueTask, previous: str) -> ReconcileResult:
    """A job with nothing to settle, or one an earlier run settled without changing its status."""
    error = task.error or {}
    next_action = error.get("next_action")
    project_id, media_ids = _handles(task)
    return ReconcileResult(
        task_id=task.task_id,
        outcome=error.get("reconciled"),
        state=task.status,
        previous_state=previous,
        reason="The job is still queued or running in gflow."
        if task.status in ("pending", "processing")
        else "The job has nothing left to settle.",
        charged=error.get("charged"),
        next_action="none" if next_action == "reconcile" else next_action,
        project_id=project_id,
        media_ids=media_ids,
    )


def _handles(task: QueueTask) -> tuple[str | None, tuple[str, ...]]:
    """The project and the media ids Flow returned for the job."""
    checkpoint = task.checkpoint or {}
    # While a submit has no recorded answer, the checkpoint's ids belong to an earlier call.
    unanswered = checkpoint.get("phase") == "submit_attempted"
    recorded: list[str] = [] if unanswered else checkpoint.get("media_ids") or []
    ids: list[str | None] = [*recorded, task.flow_media_id]
    return checkpoint.get("project_id"), tuple(dict.fromkeys(i for i in ids if i))


def _cannot_look_up(
    task: QueueTask, project_id: str | None, media_ids: tuple[str, ...]
) -> str | None:
    """Why the job names nothing the listing could prove, or None when it does."""
    if task.task_type not in SETTLEABLE_TASKS:
        return f"gflow cannot settle a {task.task_type} job yet: it may hold several generations."
    if (task.checkpoint or {}).get("phase") == "submit_attempted" and not media_ids:
        return "The job stopped before Flow answered its submit, so gflow has no id to look up."
    if not media_ids:
        return "The job recorded no media id, so gflow has nothing to look up."
    if project_id is None:
        return "The job recorded no project, so gflow does not know where to look."
    count = task.payload.get("count", 1)
    if isinstance(count, int) and len(media_ids) < count:
        return f"The job recorded {len(media_ids)} of the {count} results it asked for."
    return None


def _judge(frame: object, task_type: str, media_ids: tuple[str, ...]) -> tuple[Outcome, str]:
    """The outcome the listing proves for every media id of the job, and why."""
    try:
        listing = parse_project_contents(frame)
    except ValueError as exc:
        raise WireFormatError(
            detail=f"The project listing could not be read: {exc}.",
            route="reconcile",
            next_action="none",
            remediation_hint="Nothing was submitted or changed. Please report it with "
            "`gflow doctor` output.",
        ) from exc
    if task_type in _IMAGE_TASKS:
        # Flow answers an image submit with the finished images, so a listed one is done.
        found = ["completed" if m in listing.present else None for m in media_ids]
    else:
        records = _video_records(frame)
        found = [_video_outcome([r for r in records if r.media_id == m]) for m in media_ids]
    if not listing.complete and not {"completed", "running"}.issuperset(found):
        # Only a result that is missing, or a newer version of a failed one, can be cut off.
        return "unknown", "Flow's listing of this project may be incomplete."
    if None in found:
        return "unknown", (
            f"Flow's listing does not list {found.count(None)} of the job's {len(found)} "
            "result(s) with a status. That does not mean it was not charged."
        )
    if "running" in found:
        return "running", "Flow is still generating it."
    if set(found) == {"completed"}:
        return "completed", "Flow finished it."
    if set(found) == {"failed"}:
        messages = {r.failure_message for r in _video_records(frame) if r.media_id in media_ids}
        return "failed", "; ".join(sorted(messages))
    return "unknown", "The job's results have different outcomes in Flow."


def _video_records(frame: object) -> list[GenerationRecord]:
    try:
        return generation_records("Zzl0ze", frame)
    except WireFormatError:  # a readable listing that holds no generation record
        return []


def _video_outcome(records: list[GenerationRecord]) -> str | None:
    """One media id's outcome. A clip edited later has a record per version (#1346), and only a
    finished clip gets one, so a finished record settles it whatever the others say. A status
    gflow does not know proves a failure only with Flow's error beside it."""
    if any(r.is_done for r in records):
        return "completed"
    if any(r.is_running for r in records):
        return "running"
    if records and all(r.is_failed and r.error_code is not None for r in records):
        return "failed"
    return None


def _settle(
    task: QueueTask, unknown: ReconcileResult, outcome: Literal["completed", "failed"], reason: str
) -> ReconcileResult:
    """Record a proven outcome, unless the job changed while Flow was being read."""
    image = task.task_type in _IMAGE_TASKS
    charged: Charged
    failure: FlowApiError | None = None
    if outcome == "completed":
        charged = "no" if image else "yes"  # images spend daily quota, not credits
    else:
        charged = "maybe"  # as for a run that saw Flow fail a job it had accepted
        failure = FlowApiError(
            f"Video generation failed: {reason}",
            charged=charged,
            next_action="none",
            operation_id=unknown.media_ids[0],
            remediation_hint="Flow took this job and then reported it failed, so it may have "
            "charged for it. Check the project's credits before running it again.",
        )
    with DataStore.open(get_settings().resolved_db_path()) as store:
        repo = QueueRepository(store)
        changed = settle_reconciled(
            repo, task, charged=charged, media_id=unknown.media_ids[0], failure=failure
        )
        current = repo.get_task(task.task_id)
        if outcome == "completed":
            catalog = DataRepository(store)
            listed = not image and all(
                catalog.get_asset_by_flow_media_id(task.profile_name, media_id)
                for media_id in unknown.media_ids
            )
            reason = f"{reason} {_where(unknown, catalogued=listed)}"
    if current is None:
        raise TaskNotFoundError(detail=f"No queued job with id {task.task_id!r}.")
    if not changed:
        if _is_lost(current):
            return replace(unknown, reason="The job changed during the read. Run this again.")
        return _echo(current, task.status)
    log.info("reconcile.settled", task_id=task.task_id, outcome=outcome, state=current.status)
    return replace(
        unknown,
        outcome=outcome,
        state=current.status,
        reason=reason,
        changed=True,
        charged=charged,
        next_action="none",
    )


def _where(result: ReconcileResult, *, catalogued: bool) -> str:
    """Where the result is. ``gflow data download`` needs a video with a local catalog row."""
    in_flow = f"open project {result.project_id} in Flow"
    if not catalogued:
        return f"This command downloads nothing: {in_flow} to save {', '.join(result.media_ids)}."
    commands = ", ".join(f"`gflow data download {media_id}`" for media_id in result.media_ids)
    return f"This command downloads nothing: run {commands}, or {in_flow}."
