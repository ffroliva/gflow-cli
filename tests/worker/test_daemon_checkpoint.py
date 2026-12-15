"""Tests for worker daemon checkpoint tracking and recovery boundaries (Task 8 / #1545)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.api.dto import GenerationCheckpoint
from gflow_cli.data.store import DataStore
from gflow_cli.worker.daemon import FlowWorker
from gflow_cli.worker.queue import QueueRepository
from tests.worker.queue_helpers import claim_and_release_task


@pytest.fixture
def store(tmp_path: Path) -> Iterator[DataStore]:
    db = DataStore.open(tmp_path / "gflow_test.db")
    db.conn.execute(
        "INSERT INTO profiles(name, profile_dir, first_seen_at) "
        "VALUES ('profile', 'C:/profiles/profile', '2026-07-19T00:00:00Z')"
    )
    try:
        yield db
    finally:
        db.close()


def test_submit_refused_checkpoint_resets_to_claimed(store: DataStore, tmp_path: Path) -> None:
    repo = QueueRepository(store)
    task = repo.enqueue_task("task-refusal-1", "profile", "t2i", {"prompt": "test prompt"})
    claimed = claim_and_release_task(repo, task.task_id, claimant="worker:profile:123")
    assert claimed is not None

    worker = FlowWorker("profile", str(tmp_path / "gflow_test.db"))
    try:
        project_holder: list[str | None] = ["proj-123"]

        def save_checkpoint(
            phase: str,
            *,
            may_have_spent: bool,
            operation_id: str | None = None,
            media_ids: tuple[str, ...] = (),
            workflow_ids: tuple[str, ...] = (),
            catalog_operation_id: str | None = None,
        ) -> None:
            worker.repo.update_checkpoint(
                task.task_id,
                claimant="worker:profile:123",
                phase=phase,
                may_have_spent=may_have_spent,
                project_id=project_holder[0],
                operation_id=operation_id,
                media_ids=media_ids,
                workflow_ids=workflow_ids,
                catalog_operation_id=catalog_operation_id,
            )

        observer = worker.checkpoint_observer(
            task.task_id,
            claimant="worker:profile:123",
            project_id=project_holder,
            save_checkpoint=save_checkpoint,
        )

        # Initial submit attempt writes submit_attempted with may_have_spent=True
        observer(GenerationCheckpoint(phase="submit_attempted"))
        cp_after_submit = repo.read_checkpoint(task.task_id)
        assert cp_after_submit is not None
        assert cp_after_submit["phase"] == "submit_attempted"
        assert cp_after_submit["may_have_spent"] is True

        # When Flow refuses the submit, submit_refused resets checkpoint to claimed
        observer(GenerationCheckpoint(phase="submit_refused"))
        cp_after_refusal = repo.read_checkpoint(task.task_id)
        assert cp_after_refusal is not None
        assert cp_after_refusal["phase"] == "claimed"
        assert cp_after_refusal["may_have_spent"] is False
    finally:
        worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "expected_status", "expected_charged", "expected_action"),
    [
        ("presubmit", "failed", "no", "none"),
        ("sent_true", "failed", "maybe", "none"),
        ("after_submit_checkpoint", "indeterminate", "maybe", "reconcile"),
    ],
)
async def test_worker_untyped_exception_charged_and_checkpoint_precedence_1968(
    store: DataStore,
    tmp_path: Path,
    scenario: str,
    expected_status: str,
    expected_charged: str,
    expected_action: str,
) -> None:
    """#1968: worker records charged='no' for pre-submit untyped errors, fail-closed post-submit."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    from gflow_cli.errors import nothing_submitted
    from gflow_cli.mcp.tools import task_payload

    db_path = tmp_path / "gflow_test.db"
    repo = QueueRepository(store)
    task = repo.enqueue_task(
        f"task-1968-{scenario}",
        "profile",
        "t2i",
        {"prompt": "test prompt", "project_id": "proj-1"},
    )
    claimed = claim_and_release_task(repo, task.task_id, claimant="worker:profile:123")
    assert claimed is not None

    async def _generate_image(*_args: Any, on_checkpoint: Any = None, **_kwargs: Any) -> Any:
        if scenario == "presubmit":
            with nothing_submitted():
                raise PlaywrightTimeoutError("pre-submit click timeout")
        if scenario == "sent_true":
            with nothing_submitted(sent=lambda: True):
                raise PlaywrightTimeoutError("stray submit timeout")
        if on_checkpoint is not None:
            on_checkpoint(GenerationCheckpoint(phase="submit_attempted"))
        with nothing_submitted():
            raise PlaywrightTimeoutError("later pre-submit boom after prior spend")

    fake_client = MagicMock()
    fake_client.__aenter__ = AsyncMock(return_value=fake_client)
    fake_client.__aexit__ = AsyncMock(return_value=False)
    fake_client.generate_image = AsyncMock(side_effect=_generate_image)

    worker = FlowWorker("profile", str(db_path))
    try:
        with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
            await worker.process_task(claimed)
    finally:
        worker.close()

    updated = repo.get_task(task.task_id)
    assert updated is not None
    assert updated.status == expected_status
    assert updated.error is not None
    assert updated.error["charged"] == expected_charged
    assert updated.error["next_action"] == expected_action
    assert updated.error["retryable"] is False

    # MCP task_payload surfaces the exact same outcome.
    mcp_res = task_payload("profile", task.task_id, db_path)
    assert mcp_res["status"] == "failed"
    assert mcp_res["error"]["charged"] == expected_charged
    assert mcp_res["error"]["next_action"] == expected_action
    assert mcp_res["error"]["retryable"] is False
