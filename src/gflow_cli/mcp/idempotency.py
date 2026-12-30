"""A caller's key for one intended generation, so a repeated call cannot start a second one.

The queue row's primary key is derived from the caller's key, so SQLite decides between two
calls that race, in one process or several. The guard reaches as far as the catalog does:
callers that share one ``GFLOW_CLI_HOME``. Flow itself knows nothing about it (#2238).
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import uuid
from pathlib import Path
from typing import Annotated, Any

import structlog
from pydantic import Field

from gflow_cli.data.store import DataStore
from gflow_cli.mcp.generation_params import bad_param
from gflow_cli.mcp.tasks_extension import DETACHED, detach
from gflow_cli.worker.input_integrity import input_digests
from gflow_cli.worker.queue import QueueRepository, recover_task

log = structlog.get_logger()

_NAMESPACE = uuid.UUID("5b0c1b8e-6d0f-4c59-9b53-0f6f4f0f2238")
_MAX_LENGTH = 255

IdempotencyKeyParam = Annotated[
    str | None,
    Field(
        description=(
            "Choose a unique key for each intended generation. After a lost reply, repeat the "
            "call with the same key and arguments to recover the recorded outcome, including "
            "a failure, with idempotent_replay true and no second submission. If another process "
            "is running the job, even wait=true can return pending with the same task_id. "
            "If recovery stops before a server claims the job, repeat with the same key "
            "because polling alone cannot restart it. "
            "A different request with that key returns 400. Check charged and next_action "
            "before using a new key after a failure."
        )
    ),
]


def task_id_for(key: str) -> str:
    """The queue task id every call with ``key`` maps to. The key itself is never stored."""
    return str(uuid.uuid5(_NAMESPACE, key))


def request_sha256(
    profile: str, task_type: str, payload: dict[str, Any]
) -> tuple[str, dict[str, str]]:
    """The request digest and the local file digests it includes.

    Taken before catalog lookups rewrite the payload. Where the browser window shows is not part
    of the request.
    """
    fields = {k: v for k, v in payload.items() if v is not None and k != "browser_visibility"}
    inputs = input_digests(payload)
    body = json.dumps([profile, task_type, fields, inputs], sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest(), inputs


async def _run_orphan(profile: str, task_id: str, db_path: Path) -> None:
    """Run a row its first caller left pending. Another process may hold it, so never settle it."""
    from gflow_cli.mcp import tools  # noqa: PLC0415 - tools imports this module

    try:
        await tools._execute_claimed(profile, task_id, db_path)  # pyright: ignore[reportPrivateUsage]
    except Exception as exc:
        log.error("mcp.task.detached_failed", task_id=task_id, error_class=type(exc).__name__)


def pending_if_unfinished(reply: dict[str, Any], *, task_type: str) -> dict[str, Any]:
    """``reply``, or a handle when the job is still queued or running.

    Either caller of a shared key can find the job claimed by the other one's process. That job
    has not failed.
    """
    if "task_status" not in reply:
        return reply
    return {"status": "pending", "task_id": reply["task_id"], "task_type": task_type}


async def replay(
    profile: str, task_id: str, sha256: str, db_path: Path, *, wait: bool
) -> dict[str, Any] | None:
    """The recorded outcome of an earlier call with this key; None when there was none.

    Submits nothing for a row that was ever claimed. A row left ``pending`` was never
    submitted, so it is run now, once: the claim is atomic across processes.
    """
    from gflow_cli.mcp import tools  # noqa: PLC0415 - tools imports this module

    with DataStore.open(db_path) as store:
        repo = QueueRepository(store)
        if (task := repo.get_task(task_id)) is None:
            return None
        if task.payload.get("request_sha256") != sha256:
            return bad_param(
                "Idempotency Key Reused",
                "This idempotency_key belongs to a different request: an argument, the profile or "
                "a local file's content differs. Use a new key for a new generation.",
            )
        unfinished = task.status in ("pending", "processing")
        # Settles a job whose process died; a live one holds its lease.
        if task.status == "processing" and recover_task(repo, task_id):
            unfinished = False
    if wait and unfinished:  # a recorded outcome must not wait for the profile's other jobs
        await tools._execute_claimed(profile, task_id, db_path)  # pyright: ignore[reportPrivateUsage]
    elif task.status == "pending" and task_id not in DETACHED:
        detach(task_id, _run_orphan(profile, task_id, db_path), lambda: None)
    reply = pending_if_unfinished(
        tools.task_payload(profile, task_id, db_path), task_type=task.task_type
    )
    log.info("mcp.tool.idempotent_replay", task_id=task_id, status=reply["status"])
    return reply | {"idempotent_replay": True}


async def enqueue_or_replay(
    enqueue: functools.partial[Any], key: str, *, db_path: Path, wait: bool
) -> dict[str, Any]:
    """The handle of a new task, or the reply an earlier call with ``key`` decides."""
    if not key.strip() or len(key) > _MAX_LENGTH:
        return bad_param(
            "Invalid idempotency_key",
            f"idempotency_key must be 1 to {_MAX_LENGTH} characters and not only spaces.",
        )
    task = enqueue.keywords
    profile, task_id = task["profile"], task["task_id"]
    sha256, inputs = await asyncio.to_thread(
        request_sha256, profile, task["task_type"], task["payload"]
    )
    if (earlier := await replay(profile, task_id, sha256, db_path, wait=wait)) is not None:
        return earlier
    handle = await enqueue(sha256=sha256, request_inputs=inputs)
    if handle.get("status") == "exists":  # another call with this key inserted it first
        handle = await replay(profile, task_id, sha256, db_path, wait=wait) or handle
    return handle


def is_new_task(handle: dict[str, Any]) -> bool:
    """Whether this call queued the task, so running and settling it is this call's job."""
    return handle.get("status") == "pending" and "idempotent_replay" not in handle
