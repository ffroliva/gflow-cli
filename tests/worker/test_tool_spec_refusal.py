"""A queued task whose ``tool_specs`` no longer resolve is a refusal, not a crash (#1840).

The MCP tools refuse a bad spec before queueing (#1831), so the worker only meets one in a
row queued by an older version, or by another process whose user tool files differed.
Nothing has reached Flow then: the row must say ``charged: no`` and ``fix_input``,
before any client, project or browser exists.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from gflow_cli.data.store import DataStore
from gflow_cli.worker.daemon import FlowWorker
from gflow_cli.worker.queue import QueueRepository, QueueTask
from tests.worker.queue_helpers import claim_and_release_task

_PAYLOADS = {
    "t2i": {"prompt": "a tram at dusk", "aspect": "16:9", "count": 1},
    "t2v": {"prompt": "a tram at dusk"},
    "edit": {"prompt": "make it rain", "source_media_id": "123e4567-e89b-12d3-a456-426614174000"},
}


@pytest.fixture
def temp_db(tmp_path: Path) -> Iterator[DataStore]:
    store = DataStore.open(tmp_path / "gflow_test.db")
    store.conn.execute(
        "INSERT INTO profiles(name, profile_dir, first_seen_at) "
        "VALUES ('default', 'C:/profiles/default', '2026-06-24T00:00:00Z')"
    )
    try:
        yield store
    finally:
        store.close()


def _claimed(repo: QueueRepository, task_id: str) -> QueueTask:
    """Claim as the worker does, so the payload is decoded before the check runs."""
    claimed = claim_and_release_task(repo, task_id, "worker")
    assert claimed is not None and claimed.decoded is not None  # the payload itself is valid
    return claimed


@pytest.mark.asyncio
@pytest.mark.parametrize("task_type", sorted(_PAYLOADS))
@pytest.mark.parametrize("spec", ["nosuchtool", "creative-director:nosuchopt=1"])
async def test_a_tool_spec_that_no_longer_resolves_is_refused_before_any_client(
    temp_db: DataStore, task_type: str, spec: str
) -> None:
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id=f"task-{task_type}",
        profile_name="default",
        task_type=task_type,
        payload={**_PAYLOADS[task_type], "tool_specs": [spec]},
    )
    worker = FlowWorker("default", str(temp_db.path))
    no_client = MagicMock(side_effect=AssertionError("a client was opened"))

    try:
        with patch("gflow_cli.worker.daemon.FlowApiClient", no_client):
            await worker.process_task(_claimed(repo, task.task_id))
    finally:
        worker.close()

    row = repo.get_task(task.task_id)
    assert row is not None
    assert row.status == "failed"
    error = row.error or {}
    assert error["type"].endswith("/bad-parameter")
    assert error["errors"] == [{"field": "tools", "rule": "registered", "limit": None}]
    assert (error["charged"], error["next_action"], error["retryable"]) == (
        "no",
        "fix_input",
        False,
    )
    assert "nosuch" not in str(error)  # names from the payload are never echoed
    no_client.assert_not_called()


@pytest.mark.asyncio
async def test_a_tool_file_broken_after_queueing_is_a_configuration_refusal(
    temp_db: DataStore,
) -> None:
    from gflow_cli.config import get_settings
    from gflow_cli.tools.registry import reset_registry

    tools_dir = get_settings().user_tools_dir()
    tools_dir.mkdir(parents=True, exist_ok=True)
    (tools_dir / "broken.toml").write_text("this is = not valid = toml", encoding="utf-8")
    reset_registry()
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-broken-file",
        profile_name="default",
        task_type="t2i",
        payload={**_PAYLOADS["t2i"], "tool_specs": ["creative-director"]},
    )
    worker = FlowWorker("default", str(temp_db.path))
    no_client = MagicMock(side_effect=AssertionError("a client was opened"))
    try:
        with patch("gflow_cli.worker.daemon.FlowApiClient", no_client):
            await worker.process_task(_claimed(repo, task.task_id))
    finally:
        reset_registry()
        worker.close()

    row = repo.get_task(task.task_id)
    assert row is not None and row.error is not None
    assert row.error["type"].endswith("/configuration")
    assert (row.error["charged"], row.error["exit_code"]) == ("no", 11)
    no_client.assert_not_called()


@pytest.mark.asyncio
async def test_the_refusal_stays_charged_no_when_the_checkpoint_cannot_be_read(
    temp_db: DataStore,
) -> None:
    """Nothing was sent, so a database fault on the checkpoint read must not say ``maybe``."""
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-unreadable",
        profile_name="default",
        task_type="t2i",
        payload={**_PAYLOADS["t2i"], "tool_specs": ["nosuchtool"]},
    )
    worker = FlowWorker("default", str(temp_db.path))
    unreadable = MagicMock(side_effect=RuntimeError("database is locked"))
    try:
        with (
            patch("gflow_cli.worker.daemon.FlowApiClient", MagicMock(side_effect=AssertionError)),
            patch.object(worker.repo, "read_checkpoint", unreadable),
        ):
            await worker.process_task(_claimed(repo, task.task_id))
    finally:
        worker.close()

    row = repo.get_task(task.task_id)
    assert row is not None and row.error is not None
    assert row.status == "failed"
    assert (row.error["charged"], row.error["next_action"]) == ("no", "fix_input")
