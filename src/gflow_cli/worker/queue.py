from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any, cast

import structlog

from gflow_cli.error_docs import cli_docs_pointer
from gflow_cli.errors import (
    DataIntegrityError,
    GFlowError,
    ProfileLockedError,
    QueueSchemaError,
    ServerCancelUnavailableError,
    exit_code_for,
    is_retryable,
    legacy_exit_code_for,
    outcome_members,
)
from gflow_cli.services.image_ports import GEMINI_PROFILE, GEMINI_RECONCILE
from gflow_cli.worker import codec
from gflow_cli.worker.task_lease import task_lease as make_task_lease

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

    from gflow_cli.data.store import DataStore
    from gflow_cli.errors import Charged
    from gflow_cli.profile_lease import ProfileLease

logger = structlog.get_logger()
# Version of the persisted checkpoint document (its own small versioned dict,
# deliberately NOT merged with the api.dto GenerationCheckpoint DTO).
CHECKPOINT_SCHEMA_VERSION = 1

# Columns selected to build a QueueTask — one list, one row->task mapping.
_TASK_COLUMNS = (
    "task_id, profile_name, task_type, payload_json, status, flow_media_id, "
    "error_json, claimant, claimed_at, checkpoint_json, created_at, updated_at"
)


def _read_error(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    error = json.loads(raw)
    hint = error.get("remediation") or error.get("remediation_hint")
    if hint:
        error["remediation"] = hint
        error["remediation_hint"] = hint
    return error


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def make_checkpoint_document(
    *,
    claimant: str,
    phase: str,
    may_have_spent: bool,
    project_id: str | None,
    operation_id: str | None = None,
    media_ids: Sequence[str] = (),
    workflow_ids: Sequence[str] = (),
    catalog_operation_id: str | None = None,
    missing_media_ids: Sequence[str] = (),
    variant_results: Sequence[dict[str, Any]] = (),
    result_warnings: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Build a versioned, redacted checkpoint document for a queue task.

    Carries ONLY claimant identity, execution phase, a spend flag, the
    credit-free-recovery ``project_id`` (design-spec Appendix A / C1 spike),
    and observed Flow handles. It MUST NEVER carry prompt text, credentials,
    cookies, or signed URLs — the shape here is the allow-list.
    """
    doc: dict[str, Any] = {
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "claimant": claimant,
        "phase": phase,
        "may_have_spent": may_have_spent,
        "project_id": project_id,
        "operation_id": operation_id,
        "media_ids": list(media_ids),
        "workflow_ids": list(workflow_ids),
    }
    if catalog_operation_id is not None:
        doc["catalog_operation_id"] = catalog_operation_id
    if missing_media_ids:  # #1477: images made but not saved (a partial result)
        doc["missing_media_ids"] = list(missing_media_ids)
    if variant_results:
        doc["variant_results"] = list(variant_results)
    if result_warnings:  # e.g. saved-file checks or prompt-tool fallback; redacted facts only
        doc["result_warnings"] = list(result_warnings)
    return doc


@dataclass(frozen=True)
class QueueTask:
    task_id: str
    profile_name: str
    task_type: str
    payload: dict[str, Any]
    status: str
    flow_media_id: str | None = None
    error: dict[str, Any] | None = None
    claimant: str | None = None
    claimed_at: str | None = None
    checkpoint: dict[str, Any] | None = None
    created_at: str | None = None
    updated_at: str | None = None
    # Transient (never persisted): the validated request from the claim-time
    # decode, threaded to the executor so it does not re-derive the payload
    # mapping post-claim. Populated ONLY by the claim path; None everywhere else.
    decoded: codec.DecodedPayload | None = None


def _row_to_task(row: sqlite3.Row, decoded: codec.DecodedPayload | None = None) -> QueueTask:
    return QueueTask(
        task_id=row["task_id"],
        profile_name=row["profile_name"],
        task_type=row["task_type"],
        payload=json.loads(row["payload_json"]),
        status=row["status"],
        flow_media_id=row["flow_media_id"],
        error=_read_error(row["error_json"]),  # NOSONAR(S6663) - sqlite3.Row takes column names
        claimant=row["claimant"],
        claimed_at=row["claimed_at"],
        checkpoint=json.loads(row["checkpoint_json"]) if row["checkpoint_json"] else None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        decoded=decoded,
    )


class QueueRepository:
    def __init__(self, store: DataStore) -> None:
        self._store = store

    @property
    def store(self) -> DataStore:
        return self._store

    def enqueue_task(
        self,
        task_id: str,
        profile_name: str,
        task_type: str,
        payload: dict[str, Any],
    ) -> QueueTask:
        now = _utc_now()
        payload_str = json.dumps(payload)
        try:
            with self._store.transaction(immediate=True):
                self._store.conn.execute(
                    """
                    INSERT INTO generation_queue(
                        task_id, profile_name, task_type,
                        payload_json, status, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (task_id, profile_name, task_type, payload_str, "pending", now, now),
                )
        except sqlite3.IntegrityError as exc:
            raise DataIntegrityError(detail=str(exc), route="queue.enqueue_task") from exc

        return QueueTask(
            task_id=task_id,
            profile_name=profile_name,
            task_type=task_type,
            payload=payload,
            status="pending",
            created_at=now,
            updated_at=now,
        )

    def enqueue_once(
        self, task_id: str, profile_name: str, task_type: str, payload: dict[str, Any]
    ) -> bool:
        """Insert the row unless ``task_id`` already has one; whether this call inserted it."""
        now = _utc_now()
        with self._store.transaction(immediate=True):
            cursor = self._store.conn.execute(
                """
                INSERT INTO generation_queue(
                    task_id, profile_name, task_type, payload_json, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT(task_id) DO NOTHING
                """,
                (task_id, profile_name, task_type, json.dumps(payload), now, now),
            )
        return cursor.rowcount == 1

    def get_task(self, task_id: str) -> QueueTask | None:
        row = self._store.conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM generation_queue WHERE task_id = ?",  # noqa: S608 - constants and ? placeholders only, values stay bound
            (task_id,),
        ).fetchone()
        return _row_to_task(row) if row is not None else None

    def get_processing_tasks(self, profile_name: str) -> list[QueueTask]:
        """All currently-``processing`` rows for a profile, oldest first.

        Startup crash recovery (:func:`recover_processing`) takes the task ids from
        here and re-reads each row inside the transaction that settles it.
        """
        rows = self._store.conn.execute(
            f"""
            SELECT {_TASK_COLUMNS} FROM generation_queue
            WHERE profile_name = ? AND status = 'processing'
            ORDER BY created_at ASC
            """,  # noqa: S608 - constants and ? placeholders only, values stay bound
            (profile_name,),
        ).fetchall()
        return [_row_to_task(row) for row in rows]

    @contextmanager
    def hold_next_pending(self, profile_name: str, claimant: str) -> Generator[QueueTask | None]:
        """Claim the oldest pending task while holding its per-task lease."""
        with self._hold_task(profile_name, claimant) as task:
            yield task

    @contextmanager
    def hold_task(self, task_id: str, claimant: str) -> Generator[QueueTask | None]:
        """Claim one pending task by id while holding the same lease as recovery."""
        with self._hold_task(None, claimant, task_id=task_id) as task:
            yield task

    @contextmanager
    def _hold_task(
        self, profile_name: str | None, claimant: str, *, task_id: str | None = None
    ) -> Generator[QueueTask | None]:
        lease = None
        task: QueueTask | None = None
        try:
            with self._store.transaction(immediate=True):
                row = (
                    self._select_next_pending(profile_name)
                    if task_id is None and profile_name is not None
                    else self._select_pending_task(task_id)
                )
                if row is not None:
                    task_id = str(row["task_id"])
                    lease, task = self._acquire_task_lease_and_claim(task_id, row, claimant)
            yield task
        finally:
            if lease is not None:
                lease.release_and_remove()

    def _acquire_task_lease_and_claim(
        self, task_id: str, row: sqlite3.Row, claimant: str
    ) -> tuple[ProfileLease | None, QueueTask | None]:
        try:
            lease = make_task_lease(self._store.path, task_id)
            if not lease.try_acquire():
                return None, None
        except (GFlowError, OSError) as exc:
            logger.warning("task_lease_unavailable", task_id=task_id, exc_info=exc)
            error = (
                exc
                if isinstance(exc, GFlowError)
                else ProfileLockedError(
                    detail="The task lease could not be acquired; nothing was submitted.",
                    charged="no",
                    next_action="retry",
                )
            )
            self._store.conn.execute(
                "UPDATE generation_queue SET status = 'failed', error_json = ?, "
                "updated_at = ? WHERE task_id = ? AND status = 'pending'",
                (json.dumps(_abort_record(error)), _utc_now(), task_id),
            )
            return None, None

        try:
            task = self._claim_row(row, claimant)
        except BaseException:
            lease.release_and_remove()
            raise
        if task is None:
            lease.release_and_remove()
            return None, None
        return lease, task

    def _select_pending_task(self, task_id: str | None) -> sqlite3.Row | None:
        if task_id is None:
            return None
        return cast(
            "sqlite3.Row | None",
            self._store.conn.execute(
                f"SELECT {_TASK_COLUMNS} FROM generation_queue "  # noqa: S608
                "WHERE task_id = ? AND status = 'pending'",
                (task_id,),
            ).fetchone(),
        )

    def _select_next_pending(self, profile_name: str) -> sqlite3.Row | None:
        return cast(
            "sqlite3.Row | None",
            self._store.conn.execute(
                f"""
                SELECT {_TASK_COLUMNS} FROM generation_queue
                WHERE profile_name = ? AND status = 'pending'
                ORDER BY created_at ASC
                LIMIT 1
                """,  # noqa: S608 - constants and ? placeholders only, values stay bound
                (profile_name,),
            ).fetchone(),
        )

    def _claim_row(self, row: sqlite3.Row, claimant: str) -> QueueTask | None:
        """Decode-then-transition a selected pending row. Called INSIDE an open
        ``BEGIN IMMEDIATE`` transaction. An invalid payload is marked failed
        (no browser launch) and ``None`` returned; a valid payload is moved to
        ``processing``. Never raises for a bad payload — that would roll back
        the failure write."""
        task_id = row["task_id"]
        now = _utc_now()
        try:
            decoded = codec.decode_payload(row["task_type"], json.loads(row["payload_json"]))
        except QueueSchemaError as exc:
            error_payload = dict(exc.to_problem_details())
            error_payload.setdefault("status", 400)
            # §6.5: same shared retry classification as CLI --json / MCP.
            error_payload["retryable"] = is_retryable(exc)
            self._store.conn.execute(
                "UPDATE generation_queue "
                "SET status = 'failed', error_json = ?, updated_at = ? WHERE task_id = ?",
                (json.dumps(error_payload), now, task_id),
            )
            return None

        # Conditional transition — the WHERE status='pending' guard is
        # belt-and-suspenders under the IMMEDIATE write lock (a second claimant
        # blocks on the lock, then sees 'processing' and selects nothing).
        self._store.conn.execute(
            "UPDATE generation_queue "
            "SET status = 'processing', claimant = ?, claimed_at = ?, updated_at = ? "
            "WHERE task_id = ? AND status = 'pending'",
            (claimant, now, now, task_id),
        )
        claimed = self._store.conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM generation_queue WHERE task_id = ?",  # noqa: S608 - constants and ? placeholders only, values stay bound
            (task_id,),
        ).fetchone()
        return _row_to_task(claimed, decoded=decoded)

    def update_checkpoint(
        self,
        task_id: str,
        *,
        claimant: str,
        phase: str,
        may_have_spent: bool,
        project_id: str | None = None,
        operation_id: str | None = None,
        media_ids: Sequence[str] = (),
        workflow_ids: Sequence[str] = (),
        catalog_operation_id: str | None = None,
        missing_media_ids: Sequence[str] = (),
        variant_results: Sequence[dict[str, Any]] = (),
        result_warnings: Sequence[dict[str, Any]] = (),
    ) -> None:
        """Build (via :func:`make_checkpoint_document` — the redaction allow-list)
        and persist a checkpoint. This is the writer callers SHOULD use: routing
        every checkpoint write through the builder is the privacy guarantee (the
        low-level :meth:`write_checkpoint` accepts any dict and stays only for the
        C3 roundtrip test)."""
        self.write_checkpoint(
            task_id,
            make_checkpoint_document(
                claimant=claimant,
                phase=phase,
                may_have_spent=may_have_spent,
                project_id=project_id,
                operation_id=operation_id,
                media_ids=media_ids,
                workflow_ids=workflow_ids,
                catalog_operation_id=catalog_operation_id,
                missing_media_ids=missing_media_ids,
                variant_results=variant_results,
                result_warnings=result_warnings,
            ),
        )

    def write_checkpoint(self, task_id: str, checkpoint: dict[str, Any]) -> None:
        """Persist a versioned checkpoint document (see
        :func:`make_checkpoint_document`) onto a task row."""
        now = _utc_now()
        with self._store.transaction(immediate=True):
            self._store.conn.execute(
                "UPDATE generation_queue SET checkpoint_json = ?, updated_at = ? WHERE task_id = ?",
                (json.dumps(checkpoint), now, task_id),
            )

    def read_checkpoint(self, task_id: str) -> dict[str, Any] | None:
        """Read a task's checkpoint document, or ``None`` if unset/missing."""
        row = self._store.conn.execute(
            "SELECT checkpoint_json FROM generation_queue WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None or row["checkpoint_json"] is None:
            return None
        return cast("dict[str, Any]", json.loads(row["checkpoint_json"]))

    def checkpoint_before_submit(
        self,
        task_id: str,
        *,
        claimant: str,
        phase: str,
        may_have_spent: bool,
        project_id: str | None = None,
        media_ids: Sequence[str] = (),
        result_warnings: Sequence[dict[str, Any]] = (),
    ) -> bool:
        """Write the pre-submit checkpoint unless the row has left ``processing``; ``False`` = stop.

        One ``BEGIN IMMEDIATE`` with :func:`abort_task`'s, so the two cannot interleave:
        an abort either lands first (the worker stops, nothing is charged) or sees this
        checkpoint (the row reads ``abandoned``, ``charged: maybe``). Any other settled
        status stops it too: startup recovery in another process may have recorded the
        job as not charged.
        """
        document = make_checkpoint_document(
            claimant=claimant,
            phase=phase,
            may_have_spent=may_have_spent,
            project_id=project_id,
            media_ids=media_ids,
            result_warnings=result_warnings,
        )
        with self._store.transaction(immediate=True):
            row = self._store.conn.execute(
                "SELECT status FROM generation_queue WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is not None and row["status"] != "processing":
                return False
            self._store.conn.execute(
                "UPDATE generation_queue SET checkpoint_json = ?, updated_at = ? WHERE task_id = ?",
                (json.dumps(document), _utc_now(), task_id),
            )
        return True

    def update_task_status(
        self,
        task_id: str,
        status: str,
        flow_media_id: str | None = None,
        error: dict[str, Any] | None = None,
        only_from: tuple[str, ...] = (),
        checkpoint: dict[str, Any] | None = None,
        gemini_error: dict[str, Any] | None = None,
    ) -> None:
        """Set a task's status; with ``only_from``, only while it is still in one of those.

        A row a local abort settled (``cancelled`` / ``abandoned``, #1198) keeps its status
        and record: SEP-2663 keeps a cancelled task cancelled even if its execution
        finishes. A worker's ``flow_media_id`` still lands, for reconcile (#1199).
        ``gemini_error`` replaces ``error`` on a Gemini row, decided inside the write.
        """
        now = _utc_now()
        error_str = json.dumps(error) if error is not None else None
        gemini_str = json.dumps(gemini_error) if gemini_error is not None else None
        checkpoint_str = json.dumps(checkpoint) if checkpoint is not None else None
        guard = f" AND status IN ({','.join('?' * len(only_from))})" if only_from else ""
        try:
            with self._store.transaction(immediate=True):
                # A completed retry clears the previous attempt's error details.
                self._store.conn.execute(
                    """
                    UPDATE generation_queue
                    SET status = CASE WHEN status IN ('cancelled', 'abandoned')
                                      THEN status ELSE ? END,
                        flow_media_id = COALESCE(?, flow_media_id),
                        error_json = CASE WHEN status IN ('cancelled', 'abandoned')
                                          THEN error_json
                                          WHEN ? = 'completed'
                                          THEN NULL
                                          ELSE COALESCE(CASE WHEN profile_name = ? THEN ? END,
                                                        ?, error_json) END,
                        checkpoint_json = CASE WHEN status IN ('cancelled', 'abandoned')
                                               THEN checkpoint_json
                                               ELSE COALESCE(?, checkpoint_json) END,
                        updated_at = ?
                    WHERE task_id = ?"""  # noqa: S608 - constants and ? placeholders only, values stay bound
                    + guard,
                    (
                        status,
                        flow_media_id,
                        status,
                        GEMINI_PROFILE,
                        gemini_str,
                        error_str,
                        checkpoint_str,
                        now,
                        task_id,
                        *only_from,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise DataIntegrityError(detail=str(exc), route="queue.update_task_status") from exc


def _abort_record(exc: GFlowError) -> dict[str, Any]:
    # The same members as a worker failure record (daemon.py), exit codes included (#1202).
    return {
        **exc.to_problem_details(),
        "exit_code": exit_code_for(exc),
        "exit_code_legacy": legacy_exit_code_for(exc),
        "retryable": is_retryable(exc),
    }


@dataclass(frozen=True)
class AbortOutcome:
    previous: str  # status before the abort
    state: str  # status after it


#: The jobs ``gflow reconcile`` can settle; the others can hold several generations (#1199).
SETTLEABLE_TASKS = frozenset({"t2i", "i2i", "t2v", "i2v", "r2v"})


def abandon_error(
    subject: str, task_id: str, *, gemini: bool, task_type: str
) -> ServerCancelUnavailableError:
    """The record of a job aborted after its submit, worded for the service that has it."""
    service = "the Gemini API" if gemini else "Flow"
    exc = ServerCancelUnavailableError(
        detail=f"A gflow worker had already submitted {subject} to {service}.",
        operation_id=task_id,
        remediation_hint=(
            "A gflow worker had already submitted this job, and the request cannot be "
            f"recalled: it may still run and be charged. {GEMINI_RECONCILE}"
            if gemini
            else None
        ),
    )
    if gemini:
        exc.title = "A submitted generation cannot be cancelled"
    elif task_type in SETTLEABLE_TASKS:
        exc.remediation = f"{exc.remediation} `gflow reconcile {task_id}` settles it later."
    return exc


def abort_task(repo: QueueRepository, task_id: str) -> AbortOutcome | None:
    """Abort a job locally (``gflow cancel`` and MCP ``tasks/cancel``); ``None`` if unknown.

    * ``pending``, or ``processing`` not yet submitted -> ``cancelled``: nothing reached
      Flow, and a worker that claimed it stops at the submit gate
      (:meth:`QueueRepository.checkpoint_before_submit`).
    * ``processing`` past its submit checkpoint -> ``abandoned``: Flow cannot cancel a
      generation it has, so it may still be charged. A worker in another process keeps
      polling, so its result is still recorded for reconcile (#1199).
    * anything else is left as it is.

    The read and the write share one ``BEGIN IMMEDIATE``, so a claim or a submit
    checkpoint cannot slip between them.
    """
    store = repo.store
    with store.transaction(immediate=True):
        row = store.conn.execute(
            "SELECT status, checkpoint_json, profile_name, task_type FROM generation_queue "
            "WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            return None
        previous = row["status"]
        if previous not in ("pending", "processing"):
            return AbortOutcome(previous, previous)
        checkpoint = json.loads(row["checkpoint_json"]) if row["checkpoint_json"] else None
        if previous == "processing" and classify_interrupted(checkpoint) != "failed":
            state = "abandoned"
            error = _abort_record(
                abandon_error(
                    "it",
                    task_id,
                    gemini=row["profile_name"] == GEMINI_PROFILE,
                    task_type=row["task_type"],
                )
            )
        else:
            state = "cancelled"
            error = CANCELLED_ERROR | {"detail": "Aborted before it was submitted; nothing spent."}
        store.conn.execute(
            "UPDATE generation_queue SET status = ?, error_json = ?, updated_at = ? "
            "WHERE task_id = ?",
            (state, json.dumps(error), _utc_now(), task_id),
        )
    return AbortOutcome(previous, state)


def classify_interrupted(checkpoint: dict[str, Any] | None) -> str:
    """Truthful terminal status for a task interrupted (cancelled or crashed)
    while ``processing``, keyed on how far its checkpoint got.

    * pre-submit — no checkpoint, or ``phase`` still ``claimed`` → ``failed``
      (the credit-spending gesture never fired; nothing was spent, safe to retry).
    * post-submit — ``phase`` is ``submit_attempted``, ``remote_started``, or
      ``completed`` → ``indeterminate`` (a credit MAY have been spent and the
      outcome is unknown; it must NEVER be silently reported as ``failed`` and
      NEVER auto-resubmitted).
    """
    phase = (checkpoint or {}).get("phase")
    if phase in ("submit_attempted", "remote_started", "completed"):
        return "indeterminate"
    return "failed"


#: The record of a task a user cancelled before it submitted anything (#1201).
_CANCELLED_TYPE = "https://gflow-cli.dev/errors/cancelled"
CANCELLED_ERROR: dict[str, Any] = {
    "type": _CANCELLED_TYPE,
    "title": "Cancelled",
    "detail": "Cancelled before it ran.",
    "reason": "cancelled",
    "docs": cli_docs_pointer(_CANCELLED_TYPE),
    **outcome_members("no", "none"),
}


def _recovery_error(status: str, reason: str, profile_name: str | None = None) -> dict[str, Any]:
    if status == "indeterminate":
        indeterminate_type = "https://gflow-cli.dev/errors/indeterminate-outcome"
        return {
            "type": indeterminate_type,
            "title": "Indeterminate Generation Outcome",
            "detail": (
                f"Task interrupted ({reason}) after submit was attempted; a credit "
                "may have been spent and the outcome is unknown. NOT retried automatically."
            ),
            **({"remediation_hint": GEMINI_RECONCILE} if profile_name == GEMINI_PROFILE else {}),
            "reason": reason,
            "docs": cli_docs_pointer(indeterminate_type),
            **outcome_members("maybe", "reconcile"),
        }
    if reason == "cancelled":
        # A user's cancel is not a failure to retry, whichever pre-submit phase it hit.
        return CANCELLED_ERROR | {"detail": "Cancelled before any submit; nothing spent."}
    recovery_type = "https://gflow-cli.dev/errors/daemon-recovery"
    return {
        "type": recovery_type,
        "title": "Interrupted Before Submit",
        "detail": f"Task interrupted ({reason}) before any submit; nothing spent, safe to retry.",
        "reason": reason,
        "docs": cli_docs_pointer(recovery_type),
        **outcome_members("no", "retry"),
    }


def mark_interrupted(
    repo: QueueRepository,
    task_id: str,
    checkpoint: dict[str, Any] | None,
    reason: str,
    only_from: tuple[str, ...] = (),
) -> str:
    """Persist the truthful terminal state for one interrupted task and return it.

    For a process settling a task it ran itself (the daemon's ``CancelledError``
    handler, the MCP server's detached runs). :func:`recover_processing` settles rows
    another process may still be running, so it decides inside its write instead; both
    classify through :func:`classify_interrupted`.
    """
    status = classify_interrupted(checkpoint)
    repo.update_task_status(
        task_id,
        status=status,
        error=_recovery_error(status, reason),
        gemini_error=_recovery_error(status, reason, GEMINI_PROFILE),
        only_from=only_from,
    )
    return status


def recover_processing(
    repo: QueueRepository,
    profile_name: str,
    client: object | None = None,
    lease: Callable[[str], ProfileLease] | None = None,
) -> dict[str, int]:
    """Startup crash recovery: move every ``processing`` row for the profile to a
    truthful terminal state based on its checkpoint, instead of blanket-failing.

    NEVER calls generation — a task whose submit may have spent a credit is marked
    ``indeterminate`` (with its handle preserved in the checkpoint), never retried.

    ``client`` is the handle-only reconcile hook. Per the C1 spike (design-spec
    Appendix A) an offline handle→status readback is impossible — the Flow status
    endpoint 401s a bare ``page.request``, so only a live SPA re-poll can turn a
    handle into status. Until F1 confirms credit-free project-page re-entry, a
    ``remote_started`` task is left ``indeterminate`` and ``client`` is unused;
    it is here so the no-resubmit contract stays testable (``submit_count == 0``)
    and so D3/D4's live reconciler has its seam.

    ``lease`` maps a task id to the lease its running job holds. A live task is left
    alone when its lease is taken. Lock errors are logged and never stop server startup.
    """
    _ = client  # ponytail: reconcile hook, unused until F1 live-page readback lands
    counts = {"failed": 0, "indeterminate": 0}
    for task in repo.get_processing_tasks(profile_name):
        status = recover_task(repo, task.task_id, lease)
        if status is not None:
            counts[status] += 1
    return counts


def recover_task(
    repo: QueueRepository,
    task_id: str,
    lease: Callable[[str], ProfileLease] | None = None,
    *,
    detached_reason: str | None = None,
) -> str | None:
    """Settle a processing row whose job is gone, or return None if busy or already settled.

    A detached job that stopped before claiming its row can also settle it while pending.
    """
    lease_for_task = lease or partial(make_task_lease, repo.store.path)
    held = None
    acquired = False
    try:
        held = lease_for_task(task_id)
        acquired = held.try_acquire()
        return _settle_if_processing(repo.store, task_id, detached_reason) if acquired else None
    except (GFlowError, OSError) as exc:  # a lock/store error must not block server startup
        logger.warning("task_recovery_failed", task_id=task_id, exc_info=exc)
        return None
    finally:
        if held is not None and acquired:
            try:
                held.release_and_remove()
            except (GFlowError, OSError) as exc:
                logger.warning("task_lease_release_failed", task_id=task_id, exc_info=exc)


def _settle_if_processing(
    store: DataStore, task_id: str, detached_reason: str | None
) -> str | None:
    """Settle one interrupted row from the row as it reads inside the write; ``None`` if left."""
    with store.transaction(immediate=True):
        row = store.conn.execute(
            "SELECT status, checkpoint_json, profile_name FROM generation_queue WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        eligible = ("processing", "pending") if detached_reason else ("processing",)
        if row is None or row["status"] not in eligible:
            return None
        checkpoint = json.loads(row["checkpoint_json"]) if row["checkpoint_json"] else None
        status = classify_interrupted(checkpoint)
        reason = detached_reason or "daemon restart"
        store.conn.execute(
            "UPDATE generation_queue SET status = ?, error_json = ?, updated_at = ? "
            "WHERE task_id = ?",
            (
                status,
                json.dumps(_recovery_error(status, reason, row["profile_name"])),
                _utc_now(),
                task_id,
            ),
        )
    return status


def settle_reconciled(
    repo: QueueRepository,
    task: QueueTask,
    *,
    charged: Charged,
    media_id: str,
    failure: GFlowError | None,
) -> bool:
    """Record the outcome Flow shows for ``task`` (#1199); ``False`` if the row changed since.

    The whole row is compared, not only its status: a worker that outlived a cancel writes its
    checkpoint while the status stays ``abandoned``.

    ``failure`` is None for a generation Flow finished. A job MCP clients already read as
    cancelled (``abandoned``, or ``indeterminate`` with that reason) keeps its status, because
    SEP-2663 keeps a cancelled task cancelled; its error record gains ``reconciled`` instead.
    """
    outcome = "completed" if failure is None else "failed"
    error = task.error or {}
    record: dict[str, Any] | None
    if task.status == "abandoned" or error.get("reason") == "cancelled":
        status, checkpoint = task.status, task.checkpoint
        record = {**error, "reconciled": outcome, **outcome_members(charged, "none")}
    else:
        status, checkpoint = outcome, dict(task.checkpoint or {})
        record = _abort_record(failure) if failure is not None else None
        if failure is None:
            checkpoint["result_warnings"] = [
                *(checkpoint.get("result_warnings") or []),
                {
                    "type": "reconciled_without_download",
                    "message": "Flow finished this job after gflow lost track of it. "
                    "`gflow reconcile` settled it and downloaded nothing.",
                },
            ]
    with repo.store.transaction(immediate=True):
        if repo.get_task(task.task_id) != task:
            return False
        repo.store.conn.execute(
            "UPDATE generation_queue SET status = ?, error_json = ?, checkpoint_json = ?, "
            "flow_media_id = COALESCE(flow_media_id, ?), updated_at = ? "
            "WHERE task_id = ?",
            (
                status,
                json.dumps(record) if record is not None else None,
                json.dumps(checkpoint) if checkpoint is not None else None,
                media_id,
                _utc_now(),
                task.task_id,
            ),
        )
    return True
