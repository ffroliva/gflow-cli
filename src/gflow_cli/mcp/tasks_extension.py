"""MCP Tasks extension implementation (SEP-2663) for gflow-cli.

``tasks/get`` and ``tasks/cancel`` follow SEP-2663, which this server declares. The mcp
SDK's task types model only the older 2025-11-25 spec, so the replies are built by hand
(#1102). SEP-2663 removes ``tasks/result``: the finished result rides on ``tasks/get``.
Clients without the extension receive ``-32021`` on get, update and cancel. gflow never
requests task input, so ``tasks/update`` remains unsupported for declaring clients.
``2026-07-28`` declaring clients receive a ``CreateTaskResult`` (``resultType: "task"``)
for durable ``wait=false`` tool calls (#1105).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Coroutine
from typing import Any, cast

import structlog
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.extension import Extension, MethodBinding
from mcp.server.mcpserver.server import require_client_extension
from mcp.shared.exceptions import MCPError
from mcp.types import (
    CLIENT_CAPABILITIES_META_KEY,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    CallToolRequestParams,
    CallToolResult,
    CancelTaskRequestParams,
    ClientCapabilities,
    GetTaskRequestParams,
    RequestParams,
    TaskStatus,
    TextContent,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import ValidationError

from gflow_cli.config import get_settings
from gflow_cli.data.store import DataStore
from gflow_cli.services.image_ports import GEMINI_PROFILE, GEMINI_RECONCILE
from gflow_cli.worker.queue import SETTLEABLE_TASKS, QueueRepository, QueueTask, abort_task

log = structlog.get_logger()

_CANNOT_POLL = (
    "This client did not declare the MCP Tasks extension, so tasks/get and tasks/cancel refuse "
    "it. The job runs in the background and saves its files to the output folder; "
    "`gflow cancel {}` in a terminal stops it. Use wait=true to get the result in the reply."
)

# ``wait=false`` jobs running in this server's loop, by task id (#1097). The strong
# reference is what keeps asyncio from collecting a task mid-run.
DETACHED: dict[str, asyncio.Task[None]] = {}

_CANCEL_WAIT_S = 10.0


def detach(task_id: str, job: Coroutine[Any, Any, None], settle: Callable[[], None]) -> None:
    """Run ``job`` in the background and track it until it finishes.

    ``settle`` runs when the job is cancelled, and must be idempotent: a cancel that
    lands before the job's first step skips the job's own handlers entirely.
    """
    task = asyncio.create_task(job)
    DETACHED[task_id] = task

    def done(t: asyncio.Task[None]) -> None:
        DETACHED.pop(task_id, None)
        if t.cancelled():
            settle()

    task.add_done_callback(done)


async def drain_detached() -> None:
    """Cancel every running job and wait for each to record how far it got.

    Both servers call this before ``asyncio.run`` tears down. Its blanket cancel would
    also cancel Playwright's connection, so a job's browser could not close; and on HTTP,
    uvicorn re-raises the stop signal and kills the process before that point anyway
    (spike 2026-10-25-mcp-detached-task-shutdown).
    """
    tasks = list(DETACHED.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=_CANCEL_WAIT_S)


def _check_advice(task: QueueTask) -> str:
    if task.profile_name == GEMINI_PROFILE:
        return GEMINI_RECONCILE
    if task.task_type in SETTLEABLE_TASKS:
        return "Check the Flow project, or call gflow_reconcile_task with this task id."
    return "Check the Flow project."


def _mcp_status(task: QueueTask) -> TaskStatus:
    # SEP-2663 keeps ``failed`` for JSON-RPC errors. A generation that failed is a tool
    # result with ``isError``, which the spec files under ``completed``.
    if task.status in ("cancelled", "abandoned"):
        return "cancelled"
    if task.status in ("failed", "indeterminate"):
        # A job stopped by server shutdown (drain_detached) is still recorded this way.
        return "cancelled" if (task.error or {}).get("reason") == "cancelled" else "completed"
    if task.status == "completed":
        return "completed"
    return "working"


def _status_message(task: QueueTask) -> str | None:
    if task.task_type == "movie" and task.status in ("pending", "processing"):
        from gflow_cli.services.movie_run import movie_progress_message  # noqa: PLC0415

        return movie_progress_message(task.payload)
    error = task.error or {}
    if (outcome := error.get("reconciled")) is not None:
        return (
            f"Cancelled after a gflow worker had submitted it. Flow then {outcome} the "
            f"generation (charged: {error.get('charged')})."
        )
    gemini = task.profile_name == GEMINI_PROFILE
    if task.status == "indeterminate":
        check = _check_advice(task)
        return f"Stopped or failed after submit; a credit may have been spent. {check}"
    if task.status == "abandoned":
        service = "the request cannot be recalled" if gemini else "Flow cannot cancel it"
        return (
            f"Cancelled after a gflow worker had submitted it: {service}, so it "
            f"may still run and be charged (a credit may have been spent). {_check_advice(task)}"
        )
    if task.status == "cancelled":
        return "Cancelled before it was submitted to Flow; nothing was charged."
    return None


def _client_declares_extension(context: Any, identifier: str) -> bool:
    session = getattr(context, "session", None)
    caps = getattr(session, "client_capabilities", None)
    declared = getattr(caps, "extensions", None) if caps is not None else None
    if declared and identifier in declared:
        return True
    # A client may open with ``initialize`` and declare on each request instead (#2218).
    meta = cast("dict[str, Any]", getattr(context, "meta", None) or {})
    try:
        stated = ClientCapabilities.model_validate(meta.get(CLIENT_CAPABILITIES_META_KEY) or {})
    except ValidationError:
        return False
    return identifier in (stated.extensions or {})


def _require_tasks(context: Any, identifier: str) -> None:
    if context is not None and not _client_declares_extension(context, identifier):
        require_client_extension(context, identifier)


def _pending_task_id(result: object) -> str | None:
    if not isinstance(result, CallToolResult) or result.is_error:
        return None
    payload = result.structured_content
    if not isinstance(payload, dict):
        return None
    data = cast("dict[str, object]", payload)
    if data.get("status") != "pending":
        return None
    task_id = data.get("task_id")
    return task_id if isinstance(task_id, str) and task_id else None


def _task_view(queue_task: QueueTask) -> dict[str, Any]:
    view: dict[str, Any] = {
        "taskId": queue_task.task_id,
        "status": _mcp_status(queue_task),
        "createdAt": queue_task.created_at or "",
        "lastUpdatedAt": queue_task.updated_at or "",
        "ttlMs": None,  # rows are kept with no expiry
    }
    if (message := _status_message(queue_task)) is not None:
        view["statusMessage"] = message
    return view


class TasksExtension(Extension):
    """Extension subclass handling SEP-2663 tasks/get, tasks/cancel and task creation."""

    identifier = "io.modelcontextprotocol/tasks"

    def __init__(self, data_store: DataStore | None = None) -> None:
        self._data_store = data_store

    def set_data_store(self, data_store: DataStore) -> None:
        self._data_store = data_store

    def _get_store(self) -> DataStore:
        if self._data_store is None:
            self._data_store = DataStore.open(get_settings().resolved_db_path())
        return self._data_store

    def _get_task(self, task_id: str) -> QueueTask:
        queue_task = QueueRepository(self._get_store()).get_task(task_id)
        if queue_task is None:
            raise MCPError(INVALID_PARAMS, f"Task not found: {task_id}")
        return queue_task

    def methods(self) -> list[MethodBinding]:
        return [
            MethodBinding(
                method="tasks/get",
                params_type=GetTaskRequestParams,
                handler=self._handle_get_task,
            ),
            MethodBinding(
                method="tasks/update",
                params_type=RequestParams,
                handler=self._refuse_update,
            ),
            MethodBinding(
                method="tasks/cancel",
                params_type=CancelTaskRequestParams,
                handler=self._handle_cancel_task,
            ),
        ]

    async def intercept_tool_call(
        self,
        params: CallToolRequestParams,
        ctx: ServerRequestContext[Any, Any],
        call_next: CallNext,
    ) -> HandlerResult:
        result = await call_next(ctx)
        task_id = _pending_task_id(result)
        if task_id is None:
            return result
        reply = cast("CallToolResult", result)
        if not _client_declares_extension(ctx, self.identifier):
            reply.content.append(TextContent(type="text", text=_CANNOT_POLL.format(task_id)))
            return reply
        if ctx.protocol_version not in MODERN_PROTOCOL_VERSIONS:
            return reply
        try:
            queue_task = QueueRepository(self._get_store()).get_task(task_id)
            if queue_task is None:
                return result
            meta = {"gflow-cli.dev/reply": reply.structured_content}
            view = {"resultType": "task", **_task_view(queue_task), "_meta": meta}
            return cast("HandlerResult", view)
        except Exception:  # noqa: BLE001 - task is already committed; never drop its handle
            log.warning("mcp.task.create_result_fallback", task_id=task_id, exc_info=True)
            return result

    async def _handle_get_task(self, context: Any, params: GetTaskRequestParams) -> dict[str, Any]:
        _require_tasks(context, self.identifier)
        queue_task = self._get_task(params.task_id)
        reply = _task_view(queue_task)
        if reply["status"] == "completed":
            reply["result"] = self._tool_result(queue_task)
        return reply

    def _tool_result(self, queue_task: QueueTask) -> dict[str, Any]:
        """The finished job's tool reply: the same payload ``wait=true`` returns."""
        from gflow_cli.mcp.tools import task_payload  # tools imports this module

        payload = task_payload(queue_task.profile_name, queue_task.task_id, self._get_store().path)
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(payload, indent=2))],
            structured_content=payload,
            is_error=payload["status"] != "completed",
        ).model_dump(by_alias=True, mode="json", exclude_none=True)

    async def _refuse_update(self, context: Any, _params: RequestParams) -> None:
        # The SDK validates parameters before dispatch. Only the capability metadata matters.
        _require_tasks(context, self.identifier)
        raise MCPError(METHOD_NOT_FOUND, "Method not found", data="tasks/update")

    async def _handle_cancel_task(
        self, context: Any, params: CancelTaskRequestParams
    ) -> dict[str, Any]:
        _require_tasks(context, self.identifier)
        task_id = params.task_id
        # The same local abort as `gflow cancel` (#1198): one transaction, so a claim or a
        # submit cannot slip between its read and its write. It runs before a job of ours
        # is stopped: a cancelled/abandoned row keeps its status, so the job's own
        # CancelledError handler cannot overwrite it.
        outcome = abort_task(QueueRepository(self._get_store()), task_id)
        if outcome is None:
            raise MCPError(INVALID_PARAMS, f"Task not found: {task_id}")
        running = DETACHED.get(task_id)
        log.info(
            "mcp.task.cancel_requested",
            task_id=task_id,
            running_here=running is not None,
            state=outcome.state,
        )
        if running is not None:
            # Running in this server: stop the local wait too. Waiting keeps the next
            # tasks/get consistent with this ack.
            running.cancel()
            await asyncio.wait({running}, timeout=_CANCEL_WAIT_S)
        return {}  # SEP-2663: an empty acknowledgement; tasks/get reads the outcome
