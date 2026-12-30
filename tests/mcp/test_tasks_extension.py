"""Unit and wire tests for the MCP Tasks extension (SEP-2663, #1102)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal
from unittest.mock import AsyncMock

import pytest
from mcp import Client
from mcp.client.extension import ClientExtension, ResultClaim
from mcp.shared.exceptions import MCPError
from mcp.types import (
    CLIENT_CAPABILITIES_META_KEY,
    METHOD_NOT_FOUND,
    MISSING_REQUIRED_CLIENT_CAPABILITY,
    CallToolResult,
    CancelTaskRequestParams,
    GetTaskRequestParams,
    Request,
    Result,
)
from pydantic import ConfigDict, Field, TypeAdapter

from gflow_cli.data.store import DataStore
from gflow_cli.mcp.tasks_extension import TasksExtension
from gflow_cli.worker.queue import QueueRepository
from tests.worker.queue_helpers import claim_and_release_task


@pytest.fixture
def test_db(tmp_path: Path) -> DataStore:
    db_path = tmp_path / "test_tasks.db"
    store = DataStore.open(db_path)
    store.conn.execute(
        "INSERT OR IGNORE INTO profiles (name, first_seen_at) VALUES ('default', CURRENT_TIMESTAMP)"
    )
    return store


def _enqueue(
    store: DataStore, task_id: str, status: str = "pending", error: dict[str, Any] | None = None
) -> None:
    repo = QueueRepository(store)
    repo.enqueue_task(task_id=task_id, profile_name="default", task_type="t2i", payload={})
    if status != "pending":
        repo.update_task_status(task_id, status, error=error)


async def _get(store: DataStore, task_id: str) -> dict[str, Any]:
    ext = TasksExtension(data_store=store)
    return await ext._handle_get_task(None, GetTaskRequestParams(task_id=task_id))  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_tasks_extension_get_task_success(test_db: DataStore) -> None:
    _enqueue(test_db, "task-uuid-001")

    result = await _get(test_db, "task-uuid-001")

    assert result["taskId"] == "task-uuid-001"
    assert result["status"] == "working"
    assert "result" not in result


@pytest.mark.asyncio
async def test_tasks_extension_get_task_not_found(test_db: DataStore) -> None:
    with pytest.raises(MCPError, match="Task not found"):
        await _get(test_db, "non-existent-task")


@pytest.mark.asyncio
async def test_tasks_extension_cancel_task(test_db: DataStore) -> None:
    _enqueue(test_db, "task-uuid-002")
    ext = TasksExtension(data_store=test_db)

    ack = await ext._handle_cancel_task(  # pyright: ignore[reportPrivateUsage]
        None, CancelTaskRequestParams(task_id="task-uuid-002")
    )

    assert ack == {}  # SEP-2663: an empty acknowledgement
    assert (await _get(test_db, "task-uuid-002"))["status"] == "cancelled"
    updated_task = QueueRepository(test_db).get_task("task-uuid-002")
    assert updated_task is not None
    assert updated_task.status == "cancelled"
    # #1201: the same members as every other envelope; nothing ran, so nothing billed.
    assert updated_task.error is not None
    err = updated_task.error
    assert (err["charged"], err["next_action"], err["retryable"]) == ("no", "none", False)
    assert err["type"] == "https://gflow-cli.dev/errors/cancelled"
    assert "status" not in err  # no invented HTTP status (was 499)


@pytest.mark.asyncio
async def test_a_failed_generation_reads_completed_with_an_error_result(
    test_db: DataStore,
) -> None:
    """SEP-2663: ``failed`` is for JSON-RPC errors; a tool's own error is a completed result."""
    _enqueue(test_db, "bad", "failed", {"title": "Auth expired", "status": 401})

    got = await _get(test_db, "bad")

    assert got["status"] == "completed"
    assert got["result"]["isError"] is True
    assert got["result"]["structuredContent"]["error"]["title"] == "Auth expired"


@pytest.mark.asyncio
async def test_a_failed_row_stored_with_the_old_member_reads_both_on_tasks_get(
    test_db: DataStore,
) -> None:
    """#2140: a row written before the rename carries only ``remediation_hint``."""
    _enqueue(test_db, "old", "failed", {"title": "Auth expired", "remediation_hint": "Log in"})
    error = (await _get(test_db, "old"))["result"]["structuredContent"]["error"]
    assert error["remediation"] == error["remediation_hint"] == "Log in"


@pytest.mark.asyncio
async def test_an_indeterminate_row_never_reads_as_a_clean_success(test_db: DataStore) -> None:
    """A job stopped after submit may have billed: a cancel reads cancelled, anything else an
    error result, and both carry the credit warning."""
    _enqueue(test_db, "cancelled", "indeterminate", {"reason": "cancelled"})
    _enqueue(test_db, "killed", "indeterminate", {"title": "Interrupted"})

    cancelled = await _get(test_db, "cancelled")
    killed = await _get(test_db, "killed")

    assert cancelled["status"] == "cancelled" and "result" not in cancelled
    assert killed["status"] == "completed" and killed["result"]["isError"] is True
    for got in (cancelled, killed):
        assert "credit" in got["statusMessage"]


# ---------------------------------------------------------------------------
# The real wire, through the SDK's in-process client, in both protocol eras
# ---------------------------------------------------------------------------


class _Raw(Request[Any, str]):
    method: str
    params: dict[str, Any] | None = None


class _CreateTaskPayload(Result):
    model_config = ConfigDict(populate_by_name=True)

    result_type: Literal["task"] = Field(alias="resultType")
    task_id: str = Field(alias="taskId")
    status: str
    created_at: str = Field(alias="createdAt")
    last_updated_at: str = Field(alias="lastUpdatedAt")
    ttl_ms: int | None = Field(default=None, alias="ttlMs")


class _TasksClientExtension(ClientExtension):
    identifier = "io.modelcontextprotocol/tasks"

    def __init__(
        self, seen: list[_CreateTaskPayload] | None = None, *, with_claim: bool = True
    ) -> None:
        self._seen = seen
        self._with_claim = with_claim

    def claims(self) -> list[ResultClaim[_CreateTaskPayload]]:
        if not self._with_claim:
            return []

        async def resolve(payload: _CreateTaskPayload, _ctx: Any) -> CallToolResult:
            if self._seen is not None:
                self._seen.append(payload)
            return CallToolResult(
                content=[],
                structured_content={"status": "pending", "task_id": payload.task_id},
            )

        return [ResultClaim(result_type="task", model=_CreateTaskPayload, resolve=resolve)]


async def _wire(
    mode: str,
    method: str,
    task_id: str,
    *,
    declare_tasks: bool = True,
) -> dict[str, Any]:
    from gflow_cli.mcp.server import server

    exts = [_TasksClientExtension(with_claim=mode != "legacy")] if declare_tasks else None
    async with Client(server, mode=mode, extensions=exts) as client:
        session = client._session  # pyright: ignore[reportPrivateUsage]
        assert session is not None
        return await session.send_request(
            _Raw(method=method, params={"taskId": task_id}), TypeAdapter(dict[str, Any])
        )


def _leaves(group: BaseExceptionGroup[BaseException]) -> list[BaseException]:
    out: list[BaseException] = []
    for e in group.exceptions:
        out.extend(_leaves(e) if isinstance(e, BaseExceptionGroup) else [e])
    return out


@pytest.fixture
def served(test_db: DataStore, monkeypatch: pytest.MonkeyPatch) -> DataStore:
    from gflow_cli.mcp import server

    monkeypatch.setattr(server.tasks_extension, "_data_store", test_db)
    return test_db


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_tasks_result_is_not_a_method(served: DataStore, mode: str) -> None:
    """SEP-2663 removes tasks/result; a caller MUST get -32601."""
    _enqueue(served, "t")

    # The client's task group wraps the error it raises.
    with pytest.raises(BaseExceptionGroup) as caught:
        await _wire(mode, "tasks/result", "t")

    matched, _ = caught.value.split(MCPError)
    assert matched is not None
    codes = {e.code for e in _leaves(matched) if isinstance(e, MCPError)}
    assert codes == {METHOD_NOT_FOUND}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_tasks_get_speaks_sep_2663_on_the_wire(served: DataStore, mode: str) -> None:
    _enqueue(served, "t")

    got = await _wire(mode, "tasks/get", "t")

    assert got["taskId"] == "t" and got["status"] == "working"
    assert got["ttlMs"] is None  # rows are kept with no expiry
    assert "ttl" not in got  # the 2025-11-25 key
    assert {"createdAt", "lastUpdatedAt"} <= got.keys()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "expected"), [("legacy", {}), ("2026-07-28", {"resultType": "complete"})]
)
async def test_tasks_cancel_is_an_empty_ack_on_the_wire(
    served: DataStore, mode: str, expected: dict[str, Any]
) -> None:
    _enqueue(served, "t")

    ack = await _wire(mode, "tasks/cancel", "t")

    assert {k: v for k, v in ack.items() if k != "_meta"} == expected


@pytest.mark.asyncio
async def test_mcp_generate_image_non_blocking(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from gflow_cli.mcp.image_tools import gflow_generate_image

    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    (tmp_path / "home" / "profile_default").mkdir(parents=True, exist_ok=True)
    (tmp_path / "home" / "profile_default" / ".gflow_account").write_text("user@example.com")
    # wait=false now runs the job in the background (#1097); this test is about the handle.
    monkeypatch.setattr("gflow_cli.mcp.tools._run_detached", AsyncMock())

    resp = await gflow_generate_image(prompt="test prompt", wait=False)
    assert resp.get("status") == "pending"
    assert "task_id" in resp


@pytest.mark.sharpit(allow_n_plus_one=True)  # one tasks/cancel and tasks/get per seeded state
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_tasks_cancel_then_get_on_the_wire_per_state(served: DataStore, mode: str) -> None:
    """The MCP twin of `gflow cancel` (#1198), driven through a real client in both eras:
    queued and claimed-not-submitted read `cancelled` with nothing charged, a submitted job
    reads `cancelled` with the charge warning and stays so after its worker finishes, and a
    finished job is untouched."""
    repo = QueueRepository(served)
    for task_id in ("q", "w", "r", "d"):
        repo.enqueue_task(
            task_id=task_id,
            profile_name="default",
            task_type="t2i",
            payload={"prompt": "p", "aspect": "1:1", "count": 1},
        )
    claim_and_release_task(repo, "w", "worker")
    claim_and_release_task(repo, "r", "worker")
    repo.update_checkpoint("r", claimant="worker", phase="submit_attempted", may_have_spent=True)
    repo.update_task_status("d", "completed")

    for task_id in ("q", "w", "r", "d"):
        await _wire(mode, "tasks/cancel", task_id)
    repo.update_task_status("r", "completed", flow_media_id="m")  # its worker finishes later

    got = {t: await _wire(mode, "tasks/get", t) for t in ("q", "w", "r", "d")}
    assert {t: g["status"] for t, g in got.items()} == {
        "q": "cancelled",
        "w": "cancelled",
        "r": "cancelled",  # 2025-11-25: a cancelled task MUST remain cancelled
        "d": "completed",
    }
    assert "nothing was charged" in got["w"]["statusMessage"].lower()
    assert "may still" in got["r"]["statusMessage"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
@pytest.mark.parametrize("method", ["tasks/get", "tasks/update", "tasks/cancel"])
async def test_non_declaring_client_gets_minus_32021_without_mutating(
    served: DataStore, mode: str, method: str
) -> None:
    """SEP-2663 requires the missing-capability error before any queue operation."""
    _enqueue(served, "t")

    with pytest.raises(BaseExceptionGroup) as caught:
        await _wire(mode, method, "t", declare_tasks=False)

    matched, _ = caught.value.split(MCPError)
    assert matched is not None
    errors = [e for e in _leaves(matched) if isinstance(e, MCPError)]
    assert {e.code for e in errors} == {MISSING_REQUIRED_CLIENT_CAPABILITY}
    data = errors[0].data
    assert isinstance(data, dict)
    assert data["requiredCapabilities"]["extensions"]["io.modelcontextprotocol/tasks"] == {}
    task = QueueRepository(served).get_task("t")
    assert task is not None and task.status == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "declaration"),
    [
        ("legacy", "none"),
        ("legacy", "session"),
        ("legacy", "request"),
        ("2026-07-28", "none"),
        ("2026-07-28", "session"),
    ],
)
async def test_update_checks_capability_without_opening_the_store(
    mode: str, declaration: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp.server import server, tasks_extension

    monkeypatch.setattr(tasks_extension, "_get_store", lambda: pytest.fail("unexpected queue read"))
    extensions = (
        [_TasksClientExtension(with_claim=mode != "legacy")] if declaration == "session" else None
    )
    required = {"extensions": {"io.modelcontextprotocol/tasks": {}}}
    async with Client(server, mode=mode, extensions=extensions) as client:
        session = client._session  # pyright: ignore[reportPrivateUsage]
        assert session is not None
        for params in ({}, {"taskId": "t", "inputResponses": {"k": {"value": "private"}}}):
            if declaration == "request":
                params["_meta"] = {CLIENT_CAPABILITIES_META_KEY: required}
            with pytest.raises(MCPError) as caught:
                await session.send_request(
                    _Raw(method="tasks/update", params=params), TypeAdapter(dict[str, Any])
                )
            error = caught.value
            if declaration == "none":
                assert error.code == MISSING_REQUIRED_CLIENT_CAPABILITY
                assert error.data["requiredCapabilities"] == required
            else:
                assert error.code == METHOD_NOT_FOUND
                assert error.data == "tasks/update"
            assert "private" not in str(error) + str(error.data)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
@pytest.mark.parametrize("declare_tasks", [False, True])
async def test_wait_false_returns_create_task_result_only_for_modern_declaring_clients(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    served: DataStore,
    mode: str,
    declare_tasks: bool,
) -> None:
    """SEP-2663 (#1105): 2026-07-28 declaring clients receive resultType='task' on wait=false;
    legacy or non-declaring clients continue receiving the normal CallToolResult."""
    from gflow_cli.config import reset_settings
    from gflow_cli.mcp.server import server

    home = tmp_path / "home"
    (home / "profile_default").mkdir(parents=True, exist_ok=True)
    (home / "profile_default" / ".gflow_account").write_text("user@example.com")
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(served.path))
    reset_settings()
    monkeypatch.setattr("gflow_cli.mcp.tools._run_detached", AsyncMock())

    seen: list[_CreateTaskPayload] = []
    exts = [_TasksClientExtension(seen, with_claim=mode != "legacy")] if declare_tasks else None
    async with Client(server, mode=mode, extensions=exts) as client:
        reply = await client.call_tool("gflow_generate_image", {"prompt": "test", "wait": False})
        assert not reply.is_error
        payload = reply.structured_content
        assert isinstance(payload, dict)
        assert payload["status"] == "pending"
        task_id = payload["task_id"]
        if mode == "2026-07-28" and declare_tasks:
            assert len(seen) == 1
            assert seen[0].task_id == task_id
            assert seen[0].status == "working"
            assert seen[0].ttl_ms is None
            assert seen[0].created_at and seen[0].last_updated_at
            # The reply other clients get, with the resolved profile, is not lost.
            assert seen[0].meta is not None
            original = seen[0].meta["gflow-cli.dev/reply"]
            assert original["task_id"] == task_id and original["params"]["profile"] == "default"
            session = client._session  # pyright: ignore[reportPrivateUsage]
            assert session is not None
            got = await session.send_request(
                _Raw(method="tasks/get", params={"taskId": task_id}),
                TypeAdapter(dict[str, Any]),
            )
            assert got["taskId"] == task_id and got["status"] == "working"
        else:
            assert seen == []
            told = [c.text for c in reply.content if c.type == "text" and "gflow cancel" in c.text]
            assert len(told) == (0 if declare_tasks else 1)  # it cannot poll, so it is told
    reset_settings()


@pytest.mark.asyncio
async def test_a_declaration_on_the_request_counts_on_a_handshake_connection(
    served: DataStore,
) -> None:
    """The #2218 client shape: ``initialize`` without it, then capabilities on every call."""
    from gflow_cli.mcp.server import server

    _enqueue(served, "t")
    meta = {CLIENT_CAPABILITIES_META_KEY: {"extensions": {"io.modelcontextprotocol/tasks": {}}}}
    async with Client(server, mode="legacy") as client:
        session = client._session  # pyright: ignore[reportPrivateUsage]
        assert session is not None
        got = await session.send_request(
            _Raw(method="tasks/get", params={"taskId": "t", "_meta": meta}),
            TypeAdapter(dict[str, Any]),
        )
    assert got["status"] == "working"


@pytest.mark.asyncio
async def test_synchronous_tool_never_returns_create_task_result(
    served: DataStore,
) -> None:
    from gflow_cli.mcp.server import server

    seen: list[_CreateTaskPayload] = []
    async with Client(
        server, mode="2026-07-28", extensions=[_TasksClientExtension(seen)]
    ) as client:
        reply = await client.call_tool("gflow_list_models", {})
        assert not reply.is_error
        assert seen == []


@pytest.mark.asyncio
async def test_intercept_preserves_call_tool_result_when_store_lookup_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    served: DataStore,
) -> None:
    """If reading back the committed row fails, return the original CallToolResult handle."""
    from gflow_cli.config import reset_settings
    from gflow_cli.mcp.server import server

    home = tmp_path / "home"
    (home / "profile_default").mkdir(parents=True, exist_ok=True)
    (home / "profile_default" / ".gflow_account").write_text("user@example.com")
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(served.path))
    reset_settings()
    monkeypatch.setattr("gflow_cli.mcp.tools._run_detached", AsyncMock())

    def boom(self: QueueRepository, task_id: str) -> None:
        raise RuntimeError("transient read failure")

    monkeypatch.setattr(QueueRepository, "get_task", boom)
    seen: list[_CreateTaskPayload] = []
    try:
        async with Client(
            server, mode="2026-07-28", extensions=[_TasksClientExtension(seen)]
        ) as client:
            reply = await client.call_tool(
                "gflow_generate_image", {"prompt": "test", "wait": False}
            )
            assert not reply.is_error
            assert isinstance(reply.structured_content, dict)
            assert reply.structured_content["status"] == "pending"
            assert reply.structured_content["task_id"]
            assert seen == []
    finally:
        reset_settings()
