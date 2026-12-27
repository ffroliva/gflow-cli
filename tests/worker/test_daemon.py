from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.video import VideoResult, VideoStatus
from gflow_cli.config import reset_settings
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    DataIntegrityError,
    DataStoreError,
    FlowApiError,
    MediaAttributionError,
    UiSelectorDriftError,
)
from gflow_cli.tools.runtime import prompt_files
from gflow_cli.worker.daemon import FlowWorker
from gflow_cli.worker.queue import QueueRepository
from tests.worker.queue_helpers import claim_and_release_task


@dataclass
class FakeGeneratedImage:
    media_name: str
    dimensions: tuple[int, int] = (1024, 1024)
    workflow_id: str = "workflow-123"
    media_generation_id: str = "gen-123"
    model_name_type: str = "model-123"
    aspect_ratio: str = "1:1"
    seed: int = 12345
    fife_url: str = "http://fake"
    display_name: str | None = None  # mirrors GeneratedImage.display_name
    transport: str | None = None  # mirrors GeneratedImage.transport
    visibility: str | None = None  # mirrors GeneratedImage.visibility
    retried: bool = False  # mirrors GeneratedImage.retried


def _completed_video_result(media_id: str = "media-vid-123") -> VideoResult:
    """A real, successful VideoResult — the worker checks ``status.succeeded``,
    which only exists on the real VideoStatus (a hand-rolled fake silently broke
    this path and flipped the task to ``failed``)."""
    return VideoResult(
        status=VideoStatus(
            media_id=media_id,
            status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
        ),
        local_path=None,
        project_id="proj-abc",
        flow_operation_id="op-123",
    )


class FakeFlowApiClient:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.generate_image = AsyncMock()
        self.generate_images_batch = AsyncMock()
        self.generate_video = AsyncMock()
        self.create_project = AsyncMock()
        self.download_image = AsyncMock(return_value=Path("/tmp/fake.png"))

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return False


@pytest.fixture
def temp_db(tmp_path: Path) -> Iterator[DataStore]:
    db_file = tmp_path / "gflow_test.db"
    # Ensure tables are created by applying migrations
    store = DataStore.open(db_file)
    store.conn.execute(
        "INSERT INTO profiles(name, profile_dir, first_seen_at) "
        "VALUES ('default', 'C:/profiles/default', '2026-06-24T00:00:00Z')"
    )
    store.conn.execute(
        "INSERT INTO profiles(name, profile_dir, first_seen_at) "
        "VALUES ('other_profile', 'C:/profiles/other', '2026-06-24T00:00:00Z')"
    )
    try:
        yield store
    finally:
        store.close()


def test_queue_repository_crud(temp_db: DataStore) -> None:
    repo = QueueRepository(temp_db)

    # 1. Enqueue a task
    task = repo.enqueue_task(
        task_id="task-123",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "test prompt", "aspect": "1:1"},
    )
    assert task.task_id == "task-123"
    assert task.status == "pending"
    assert task.payload == {"prompt": "test prompt", "aspect": "1:1"}

    # 2. Get the task
    task_fetched = repo.get_task("task-123")
    assert task_fetched is not None
    assert task_fetched.task_id == "task-123"
    assert task_fetched.status == "pending"
    assert task_fetched.payload == {"prompt": "test prompt", "aspect": "1:1"}

    # 3. Claim the next pending task (atomic pending -> processing; get_next_pending_task
    #    was retired — the claim is the only read-then-transition path now).
    with repo.hold_next_pending("default", "test-claimant") as claimed:
        assert claimed is not None
        assert claimed.task_id == "task-123"
        assert claimed.status == "processing"
        assert claimed.claimant == "test-claimant"

    # 4. No pending task remains for a non-existent profile
    with repo.hold_next_pending("other_profile", "test-claimant") as none_claimed:
        assert none_claimed is None

    # 5. The claim already moved the row to processing
    task_updated = repo.get_task("task-123")
    assert task_updated is not None
    assert task_updated.status == "processing"


@pytest.mark.asyncio
async def test_worker_process_t2i_single(temp_db: DataStore) -> None:
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-single",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape", "aspect": "16:9", "count": 1},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(
        project_id="project-abc", title="Test Project"
    )
    fake_client.generate_image.return_value = FakeGeneratedImage(media_name="media-img-123")

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    # Check database updates
    updated = repo.get_task("task-t2i-single")
    assert updated is not None
    assert updated.status == "completed"
    assert updated.flow_media_id == "media-img-123"
    assert updated.error is None
    fake_client.generate_image.assert_called_once()
    worker.close()


@pytest.mark.asyncio
async def test_worker_process_t2i_batch(temp_db: DataStore) -> None:
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-batch",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape", "aspect": "16:9", "count": 3},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(
        project_id="project-abc", title="Test Project"
    )
    fake_client.generate_images_batch.return_value = [
        FakeGeneratedImage(media_name="media-img-batch-1"),
        FakeGeneratedImage(media_name="media-img-batch-2"),
    ]

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    # Check database updates
    updated = repo.get_task("task-t2i-batch")
    assert updated is not None
    assert updated.status == "completed"
    assert updated.flow_media_id == "media-img-batch-1"
    fake_client.generate_images_batch.assert_called_once()
    worker.close()


@pytest.mark.asyncio
async def test_a_short_reply_keeps_the_numbered_output_file(
    temp_db: DataStore, tmp_path: Path
) -> None:
    """#1489: ``count=2`` with one image back still writes ``x_1.png``, never ``x.png``."""
    out_file = tmp_path / "x.png"
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-short-out-file",
        profile_name="default",
        task_type="t2i",
        payload={
            "prompt": "a lighthouse",
            "count": 2,
            "out_dir": str(tmp_path),
            "output_file": str(out_file),
        },
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="t")
    fake_client.generate_images_batch.return_value = [FakeGeneratedImage(media_name="media-1")]

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    (call,) = fake_client.download_image.await_args_list
    assert call.args[1] == tmp_path / "x_1.png"
    worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("project_name", "saved_title", "title_unconfirmed"),
    [
        ("Client pitch deck", "Client pitch deck", False),
        ("Client pitch deck", "Flow default", True),
        (None, "gflow-cli Dec 05, 09:00 PM", False),
        (None, "Flow default", True),
    ],
)
async def test_an_agent_supplied_project_name_becomes_the_created_project_title(
    temp_db: DataStore,
    project_name: str | None,
    saved_title: str,
    title_unconfirmed: bool,
) -> None:
    """#628: the daemon must read the key the MCP tool actually writes.

    ``mcp/tools.py`` writes ``payload["project_name"]`` and documents the parameter
    as "human-readable project title to use when creating a fresh Flow project".
    The daemon read ``payload["project_title"]`` — a key nothing in the codebase has
    ever written — so the name was dropped on every call and each fresh project was
    created as the hardcoded fallback instead.
    """
    from gflow_cli.api.dto import ProjectInfo
    from gflow_cli.worker import codec

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-project-name",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "a lighthouse", "count": 2, "project_name": project_name},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = ProjectInfo(
        "project-abc", saved_title, title_unconfirmed=title_unconfirmed
    )
    fake_client.generate_images_batch.return_value = [FakeGeneratedImage(media_name="media-1")]

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    fake_client.create_project.assert_awaited_once_with(title=project_name)
    assert fake_client.generate_images_batch.await_args.kwargs["project_id"] == "project-abc"
    completed = repo.get_task(task.task_id)
    assert completed is not None and completed.status == "completed"
    warning_types = [w["type"] for w in codec.task_warnings(completed).get("warnings", [])]
    assert ("project_title_unconfirmed" in warning_types) == title_unconfirmed
    worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("title_unconfirmed", [False, True])
async def test_an_agent_supplied_project_name_titles_the_video_project_too(
    temp_db: DataStore, title_unconfirmed: bool
) -> None:
    """#864: the MCP video tool writes ``project_name`` exactly as the image tool does,
    and ``gflow video t2v --project-name`` honours it — the video branch read nothing.
    #1784: a title Flow did not confirm is reported as a task warning."""
    from gflow_cli.api.dto import ProjectInfo
    from gflow_cli.worker import codec

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2v-project-name",
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "a crane", "aspect": "16:9", "project_name": "Client reel"},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = ProjectInfo(
        "project-v", "Client reel", title_unconfirmed=title_unconfirmed
    )
    fake_client.generate_video.return_value = _completed_video_result("media-v")

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    fake_client.create_project.assert_awaited_once_with(title="Client reel")
    assert fake_client.generate_video.await_args.kwargs["project_id"] == "project-v"
    completed = repo.get_task(task.task_id)
    assert completed is not None and completed.status == "completed"
    warnings = codec.task_warnings(completed).get("warnings", [])
    unconfirmed = [w for w in warnings if w["type"] == "project_title_unconfirmed"]
    assert [w["project_id"] for w in unconfirmed] == (["project-v"] if title_unconfirmed else [])
    worker.close()


@pytest.mark.asyncio
async def test_worker_process_t2v(temp_db: DataStore) -> None:
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2v",
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "cinematic camera movement", "aspect": "16:9"},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.generate_video.return_value = _completed_video_result("media-vid-123")

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    # Check database updates
    updated = repo.get_task("task-t2v")
    assert updated is not None
    assert updated.status == "completed"
    assert updated.flow_media_id == "media-vid-123"
    fake_client.generate_video.assert_called_once()
    worker.close()


@pytest.mark.asyncio
async def test_worker_falls_back_to_configured_video_cap(
    monkeypatch: pytest.MonkeyPatch, temp_db: DataStore
) -> None:
    from gflow_cli.config import Settings
    from gflow_cli.worker import daemon

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2v-credit-cap",
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "cat"},
    )
    worker = FlowWorker("default", str(temp_db.path))
    client = FakeFlowApiClient()
    client.generate_video.return_value = _completed_video_result()
    monkeypatch.setattr(daemon, "get_settings", lambda: Settings(max_credits=6))
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=client):
        await worker.process_task(task)
    request = client.generate_video.await_args.kwargs["req"]
    assert request.max_credits == 6
    worker.close()


@pytest.mark.asyncio
async def test_worker_passes_cached_settings_to_image_client(temp_db: DataStore) -> None:
    """The client must reuse the worker's cached settings object.

    A bare ``Settings()`` inside FlowApiClient re-reads the .env files live per
    task, so a mid-run edit to ``$GFLOW_CLI_HOME/.env`` yields a client whose
    config disagrees with the headless/transport/out_dir the task derived from
    ``get_settings()`` (#240 review finding).
    """
    from gflow_cli.config import get_settings

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-settings",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape", "aspect": "16:9", "count": 1},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="p-1", title="T")
    fake_client.generate_image.return_value = FakeGeneratedImage(media_name="media-img-s")

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client) as client_cls:
        await worker.process_task(task)

    assert client_cls.call_args.kwargs.get("settings") is get_settings()
    worker.close()


@pytest.mark.asyncio
async def test_worker_passes_cached_settings_to_video_client(temp_db: DataStore) -> None:
    from gflow_cli.config import get_settings

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2v-settings",
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "cinematic camera movement", "aspect": "16:9"},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.generate_video.return_value = _completed_video_result("media-vid-s")

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client) as client_cls:
        await worker.process_task(task)

    assert client_cls.call_args.kwargs.get("settings") is get_settings()
    worker.close()


@pytest.mark.asyncio
async def test_worker_t2v_recording_failure_does_not_fail_task(temp_db: DataStore) -> None:
    """A credit-spent video that succeeds must stay 'completed' even if the
    post-success data-layer recording raises — recording is best-effort."""
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-rec-fail",
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "cinematic camera movement", "aspect": "16:9"},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.generate_video.return_value = _completed_video_result("media-vid-rec")

    failing_recorder = MagicMock()
    failing_recorder.record_completed_video.side_effect = RuntimeError("DB write failed")

    with (
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client),
        patch("gflow_cli.worker.daemon.OperationRecorder", return_value=failing_recorder),
    ):
        await worker.process_task(task)

    updated = repo.get_task("task-rec-fail")
    assert updated is not None
    assert updated.status == "completed"
    assert updated.flow_media_id == "media-vid-rec"
    assert updated.error is None
    worker.close()


@pytest.mark.asyncio
async def test_worker_applies_tool_specs_to_prompt(
    temp_db: DataStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tool_specs in the payload must expand the prompt before generation —
    mirroring the CLI --tool flag. Previously they were packed but never applied,
    making the MCP `tools` parameter a silent no-op."""
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-tool",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "a cat", "tool_specs": ["creative-director"], "count": 1},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="p", title="T")
    fake_client.generate_image.return_value = FakeGeneratedImage(media_name="m")

    def _fake_apply(
        text: str, specs: tuple[str, ...], *, category: str, quiet: bool, warning_sink=None
    ):
        allowed.append(prompt_files.get())
        return (f"EXPANDED::{text}", text, None)

    allowed: list[object] = []
    monkeypatch.setattr("gflow_cli._cli_helpers.apply_tool_option", _fake_apply)

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    req = fake_client.generate_image.call_args.kwargs["req"]
    assert req.prompt == "EXPANDED::a cat"
    assert allowed == [{}]  # a job that names no prompt file may open none
    worker.close()


@pytest.mark.asyncio
async def test_worker_applies_tool_specs_to_video_prompt(
    temp_db: DataStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tool_specs must also expand the prompt on the video path (_build_video_request)."""
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-tool-vid",
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "a dog", "aspect": "16:9", "tool_specs": ["creative-director"]},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.generate_video.return_value = _completed_video_result("media-vid-tool")

    def _fake_apply(
        text: str, specs: tuple[str, ...], *, category: str, quiet: bool, warning_sink=None
    ):
        return (f"EXPANDED::{text}", text, None)

    monkeypatch.setattr("gflow_cli._cli_helpers.apply_tool_option", _fake_apply)

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    req = fake_client.generate_video.call_args.kwargs["req"]
    assert req.prompt == "EXPANDED::a dog"
    worker.close()


def _warning_apply(
    text: str, specs: tuple[str, ...], *, category: str, quiet: bool, warning_sink=None
):
    if warning_sink is not None:
        warning_sink.append(
            {"type": "prompt_tool_fallback", "tool": "creative-director", "message": "m"}
        )
    return (text, None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("submit_first", [False, True])
async def test_a_failed_video_task_still_reports_the_tool_fallback(
    temp_db: DataStore, monkeypatch: pytest.MonkeyPatch, submit_first: bool
) -> None:
    """The warning is saved when the prompt tool falls back, so a task that fails before
    the submit checkpoint — or right after it, which rewrites the document — keeps it."""
    from gflow_cli.api.dto import GenerationCheckpoint
    from gflow_cli.worker import codec

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-warn",
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "a dog", "aspect": "16:9", "tool_specs": ["creative-director"]},
    )
    worker = FlowWorker("default", str(temp_db.path))
    # The submit gate needs a claimed row.
    task = claim_and_release_task(repo, task.task_id, "worker:test")
    assert task is not None
    fake_client = FakeFlowApiClient()

    async def _fail(**kwargs: Any) -> None:
        if submit_first:
            kwargs["on_checkpoint"](GenerationCheckpoint(phase="submit_attempted"))
        raise FlowApiError(429, "Rate limit exceeded", route="video.generate")

    fake_client.generate_video.side_effect = _fail
    monkeypatch.setattr("gflow_cli._cli_helpers.apply_tool_option", _warning_apply)

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    failed = repo.get_task("task-warn")
    assert failed is not None
    assert failed.status == "failed"
    warnings = codec.task_warnings(failed)["warnings"]
    assert [w["type"] for w in warnings] == ["prompt_tool_fallback"]
    worker.close()


@pytest.mark.asyncio
async def test_worker_process_failure_logs_rfc9457(temp_db: DataStore) -> None:
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-fail",
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "failsafe"},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    # Trigger a typed GFlowError subclass or general error
    fake_client.generate_video.side_effect = FlowApiError(
        429,
        "Rate limit exceeded",
        route="video.generate",
    )

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    # Check database updates
    updated = repo.get_task("task-fail")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.flow_media_id is None
    assert updated.error is not None
    assert updated.error["type"] == "https://gflow-cli.dev/errors/api-error"
    assert updated.error["title"] == "Flow API error"
    assert updated.error["exit_code"] == 1
    assert "Rate limit exceeded" in updated.error["detail"]
    worker.close()


@pytest.mark.asyncio
async def test_worker_poll_loop_processes_tasks(temp_db: DataStore) -> None:
    repo = QueueRepository(temp_db)
    repo.enqueue_task(
        task_id="task-poll-1",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "prompt 1"},
    )
    repo.enqueue_task(
        task_id="task-poll-2",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "prompt 2"},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="proj", title="Test Project")
    fake_client.generate_image.side_effect = [
        FakeGeneratedImage(media_name="img-1"),
        FakeGeneratedImage(media_name="img-2"),
    ]

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        # Run worker loop in background task
        loop_task = asyncio.create_task(worker.start())
        # Let it run briefly
        await asyncio.sleep(0.5)
        # Stop worker
        worker.stop()
        await loop_task

    # Both tasks should be completed
    t1 = repo.get_task("task-poll-1")
    t2 = repo.get_task("task-poll-2")
    assert t1 is not None and t1.status == "completed"
    assert t2 is not None and t2.status == "completed"
    worker.close()


@pytest.mark.asyncio
async def test_worker_loop_reraises_cancellation(temp_db: DataStore) -> None:
    """Cancelling the worker loop must propagate asyncio.CancelledError instead
    of swallowing it, so cooperative cancellation works on daemon shutdown.

    Regression for SonarCloud python:S7497 (cancellation must be re-raised).
    """
    worker = FlowWorker("default", str(temp_db.path))
    # No pending tasks, so the loop parks in `await asyncio.sleep(...)`.
    loop_task = asyncio.create_task(worker.start())
    await asyncio.sleep(0.05)

    loop_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await loop_task

    worker.close()


def test_worker_build_image_request_parses_instructions(temp_db: DataStore) -> None:
    from gflow_cli.api.image import AgentInstruction

    worker = FlowWorker("default", str(temp_db.path))
    payload = {
        "prompt": "a fluffy cat",
        "instructions": [
            "instruction A",
            {"text": "instruction B", "enabled": False},
        ],
    }
    req = worker._build_image_request(payload)
    assert req.instructions == (
        AgentInstruction("instruction A", enabled=True),
        AgentInstruction("instruction B", enabled=False),
    )
    worker.close()


def test_worker_build_image_request_parses_instructions_with_references(temp_db: DataStore) -> None:
    from gflow_cli.api.image import AgentInstruction

    worker = FlowWorker("default", str(temp_db.path))
    payload = {
        "prompt": "a fluffy cat",
        "instructions": [
            {
                "text": "instruction A",
                "enabled": True,
                "image_media_ids": ["media-uuid-1"],
                "character_ids": ["char-uuid-2"],
            }
        ],
    }
    req = worker._build_image_request(payload)
    assert req.instructions == (
        AgentInstruction(
            "instruction A",
            enabled=True,
            image_media_ids=("media-uuid-1",),
            character_ids=("char-uuid-2",),
        ),
    )
    worker.close()


@pytest.mark.asyncio
async def test_worker_t2i_guard_blocks_already_recorded_media(temp_db: DataStore) -> None:
    """Pre-download attribution guard (#281): if the driver hands back media
    already recorded in local history for this profile, the worker must fail
    the task WITHOUT downloading anything — mirrors the guard already wired
    into ``cli_image._run_t2i``/``_run_i2i`` and ``image_batch._download_results``.

    The guard logic itself lives on ``OperationRecorder.verify_media_attribution``
    (issue #283 consolidation) and is unit-tested in ``tests/data/test_recorder.py``;
    this test only proves the worker calls it before downloading.
    """
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-guard",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape", "aspect": "16:9", "count": 1},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="T")
    fake_client.generate_image.return_value = FakeGeneratedImage(media_name="already-recorded")

    already_recorded_recorder = MagicMock()
    already_recorded_recorder.is_media_recorded.return_value = True
    already_recorded_recorder.verify_media_attribution.side_effect = MediaAttributionError(
        "the driver returned media that already exists in local history — "
        "wrong-media attribution (#281); nothing was downloaded: already-recorded"
    )

    with (
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client),
        patch(
            "gflow_cli.worker.daemon.OperationRecorder",
            return_value=already_recorded_recorder,
        ),
    ):
        await worker.process_task(task)

    fake_client.download_image.assert_not_called()
    already_recorded_recorder.record_generated_images.assert_not_called()

    updated = repo.get_task("task-t2i-guard")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.error is not None
    assert updated.error["type"] == "https://gflow-cli.dev/errors/media-attribution"
    assert "already-recorded" in updated.error["detail"]
    worker.close()


@pytest.mark.asyncio
async def test_worker_t2i_record_data_integrity_error_escalates(temp_db: DataStore) -> None:
    """Collision escalation (#281, third defense layer): a ``DataIntegrityError``
    from ``recorder.record_generated_images`` means the write itself violated a
    local DB constraint (most likely per-profile ``flow_media_id`` uniqueness) —
    the just-downloaded file may be a pre-existing asset. Must surface as
    ``MediaAttributionError``, not the generic warn-and-continue path.
    """
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-integrity",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape", "aspect": "16:9", "count": 1},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="T")
    fake_client.generate_image.return_value = FakeGeneratedImage(media_name="media-collision")

    failing_recorder = MagicMock()
    failing_recorder.is_media_recorded.return_value = False
    failing_recorder.record_generated_images.side_effect = DataIntegrityError(
        "UNIQUE constraint failed: assets.profile_name, assets.flow_media_id",
        route="data.upsert_asset",
    )

    with (
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client),
        patch("gflow_cli.worker.daemon.OperationRecorder", return_value=failing_recorder),
    ):
        await worker.process_task(task)

    fake_client.download_image.assert_called_once()

    updated = repo.get_task("task-t2i-integrity")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.error is not None
    assert updated.error["type"] == "https://gflow-cli.dev/errors/media-attribution"
    assert "media-collision" in updated.error["detail"]
    worker.close()


@pytest.mark.asyncio
async def test_worker_t2i_unrelated_data_integrity_route_is_not_escalated(
    temp_db: DataStore,
) -> None:
    """Route-scoped escalation (#281/#282 review): a ``DataIntegrityError``
    whose ``route`` is NOT the asset-collision constraint (e.g. a bare
    ``link_operation_asset`` write failure) must surface as a plain
    ``DataIntegrityError`` — never mislabeled as ``MediaAttributionError``.
    """
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-unrelated-integrity",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape", "aspect": "16:9", "count": 1},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="T")
    fake_client.generate_image.return_value = FakeGeneratedImage(media_name="media-unrelated")

    failing_recorder = MagicMock()
    failing_recorder.is_media_recorded.return_value = False
    failing_recorder.record_generated_images.side_effect = DataIntegrityError(
        "FK constraint failed", route="data.link_operation_asset"
    )

    with (
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client),
        patch("gflow_cli.worker.daemon.OperationRecorder", return_value=failing_recorder),
    ):
        await worker.process_task(task)

    fake_client.download_image.assert_called_once()

    updated = repo.get_task("task-t2i-unrelated-integrity")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.error is not None
    assert updated.error["type"] == "https://gflow-cli.dev/errors/data-integrity"
    assert updated.error["type"] != "https://gflow-cli.dev/errors/media-attribution"
    worker.close()


@pytest.mark.asyncio
async def test_worker_t2i_record_generic_data_store_error_unchanged(temp_db: DataStore) -> None:
    """A generic (non-integrity) ``DataStoreError`` from the record call must
    NOT be escalated to ``MediaAttributionError`` — this is the pre-#281
    behaviour and must stay a plain data-store failure.
    """
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-datastore",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape", "aspect": "16:9", "count": 1},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="T")
    fake_client.generate_image.return_value = FakeGeneratedImage(media_name="media-db-error")

    failing_recorder = MagicMock()
    failing_recorder.is_media_recorded.return_value = False
    failing_recorder.record_generated_images.side_effect = DataStoreError("database is locked")

    with (
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client),
        patch("gflow_cli.worker.daemon.OperationRecorder", return_value=failing_recorder),
    ):
        await worker.process_task(task)

    fake_client.download_image.assert_called_once()

    updated = repo.get_task("task-t2i-datastore")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.error is not None
    assert updated.error["type"] == "https://gflow-cli.dev/errors/data-store"
    assert updated.error["type"] != "https://gflow-cli.dev/errors/media-attribution"
    worker.close()


@pytest.mark.asyncio
async def test_worker_failure_persists_failed_operation(temp_db: DataStore) -> None:
    """#341: a failed task writes BOTH generation_queue.error_json AND a
    terminal FAILED row in the operations table (operations own terminal truth)."""
    from gflow_cli.errors import WafRejectionError

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-fail",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "blocked prompt"},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="T")
    fake_client.generate_image.side_effect = WafRejectionError("blocked by WAF", status=403)

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    updated = repo.get_task("task-t2i-fail")
    assert updated is not None
    assert updated.status == "failed"

    row = temp_db.conn.execute(
        "SELECT command, mode, status, error_type FROM operations WHERE status='failed'"
    ).fetchone()
    assert row is not None
    assert row[0] == "worker t2i"
    assert row[1] == "t2i"
    assert row[3] == "waf-rejection"
    worker.close()


@pytest.mark.asyncio
async def test_worker_error_json_retryable_matches_cli(temp_db: DataStore) -> None:
    """§6.5 (S24): the persisted queue error payload carries the shared retryable
    classification — FlowAppError must read retryable like every other surface."""
    from gflow_cli.errors import FlowAppError, is_retryable

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-flow-app",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape"},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="T")
    exc = FlowAppError("Flow web app crashed")
    fake_client.generate_image.side_effect = exc

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    updated = repo.get_task("task-t2i-flow-app")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.error is not None
    assert updated.error["retryable"] is True
    assert updated.error["retryable"] is is_retryable(exc)
    assert updated.error["exit_code"] == 31
    # #1201: the queued envelope carries the members too, agreeing with retryable.
    assert (updated.error["charged"], updated.error["next_action"]) == ("maybe", "retry")
    worker.close()


@pytest.mark.asyncio
async def test_migrated_host_error_crosses_the_queued_path(temp_db: DataStore) -> None:
    """#639: the MCP surface is repaired by the same shared-transport fix as the CLI,
    but only if the envelope survives the queue.

    The flag reaches an MCP client only through this persisted queue row, which is
    different code from the CLI ``--json`` path. The handoff is a one-way per-account
    flag (settled 2026-09-04), so ``retryable`` is ``False`` here: an orchestrator that
    re-ran on it would burn a doomed attempt each time.
    """
    from gflow_cli.errors import FlowHostMigratedError, is_retryable

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-migrated-host",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape"},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="T")
    exc = FlowHostMigratedError(detail="Flow served this project from flow.google.com")
    fake_client.generate_image.side_effect = exc

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    updated = repo.get_task("task-t2i-migrated-host")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.error is not None
    assert updated.error["exit_code"] == 36
    assert updated.error["retryable"] is False
    assert updated.error["retryable"] is is_retryable(exc)
    worker.close()


async def test_a_create_with_an_unknown_outcome_is_not_retryable_on_the_queue(
    temp_db: DataStore,
) -> None:
    """#1037: the worker creates the project itself. A create whose click was sent but
    whose outcome is unknown must reach an MCP caller as exit 7, ``retryable: False``:
    an agent that retried on it would make a second project."""
    from gflow_cli.errors import RpcResponseUnavailableError

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-create-unknown",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape"},
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.side_effect = RpcResponseUnavailableError(
        detail="no readable jHPbke reply", route="batchexecute:jHPbke"
    )

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    updated = repo.get_task("task-t2i-create-unknown")
    assert updated is not None and updated.error is not None
    assert updated.status == "failed"
    assert updated.error["exit_code"] == 7
    assert updated.error["exit_code_legacy"] == 7  # #1202: always the legacy code
    assert updated.error["retryable"] is False
    fake_client.generate_image.assert_not_called()
    worker.close()


async def test_the_no_flow_access_verdict_crosses_the_queued_path(temp_db: DataStore) -> None:
    """The MCP twin of exit 39, run rather than reasoned about (AGENTS.md § second law).

    ``daemon.py`` names no error class: it resolves an exit code by walking
    ``EXIT_CODE_MAP`` and taking the first ``isinstance`` hit, with a fallback of **1**.
    A class registered in the map but shadowed by a broader earlier entry would reach an
    agent as a generic failure with no remediation, and every CLI-side test would still
    pass. So this drives the real ``process_task`` and reads the persisted row back.

    ``remediation_hint`` is asserted because it is the only part an agent can act on: a
    correct exit code attached to "run auth login" would still send it round the loop.
    """
    from gflow_cli.errors import FlowAccessUnavailableError, is_retryable

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2i-no-flow-access",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "scenic landscape"},
    )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="T")
    exc = FlowAccessUnavailableError(detail="Flow served its unavailable screen")
    fake_client.generate_image.side_effect = exc

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    updated = repo.get_task("task-t2i-no-flow-access")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.error is not None
    assert updated.error["exit_code"] == 39, "shadowed by an earlier EXIT_CODE_MAP entry"
    assert updated.error["retryable"] is False
    assert updated.error["retryable"] is is_retryable(exc)
    hint = str(updated.error.get("remediation_hint", "")).casefold()
    assert "subscription" in hint or "google ai" in hint, hint
    assert "auth login" not in hint, "an agent told to re-login would loop forever"
    worker.close()


# ---------------------------------------------------------------------------
# #776 — what an MCP caller actually receives when a click never lands
#
# The Iron Law applies to the MCP twin separately: the CLI and the queued path are
# two doors, and the adapter — not the shared transport — was always the risk. These
# two run the SAME `process_task` branch with the two exception shapes, so the
# difference between them is attributable to the retyping and nothing else.
# ---------------------------------------------------------------------------


async def _fail_t2v_with(temp_db: DataStore, exc: BaseException, task_id: str) -> dict:
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id=task_id,
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "a click that never lands"},
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.generate_video.side_effect = exc
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)
    updated = repo.get_task(task_id)
    worker.close()
    assert updated is not None and updated.error is not None
    return updated.error


@pytest.mark.asyncio
async def test_a_bare_timeout_reaches_an_mcp_caller_as_a_hash(temp_db: DataStore) -> None:
    """The control, and the reason #776 was unactionable over MCP.

    A non-``GFlowError`` takes `daemon.py`'s `else` branch, which ships a SHA-256 of the
    message, never the message (it can carry tokens). #1343: it also names the qualified
    exception class, which is safe to share and tells a Playwright timeout from a builtin one.
    """
    error = await _fail_t2v_with(temp_db, TimeoutError("Timeout 5000ms exceeded"), "task-776-bare")
    assert error["exit_code"] == 1
    assert error["exit_code_legacy"] == 1  # #1202
    assert error["detail"].startswith("sha256:")
    assert "settings-trigger" not in error["detail"]
    assert error["class"] == "builtins.TimeoutError"  # #1343
    # #1201: the untyped branch carries the same members, and proves nothing about billing.
    assert (error["charged"], error["next_action"]) == ("maybe", "none")


@pytest.mark.asyncio
async def test_the_typed_failure_reaches_an_mcp_caller_as_problem_details(
    temp_db: DataStore,
) -> None:
    """The fix, measured on the surface it changes most.

    Retyping the raise site is the whole MCP repair: the same failure now takes the
    ``isinstance(exc, GFlowError)`` branch and arrives as RFC 9457 problem details with
    exit 23 and the locator intact.
    """
    detail = (
        "migrated host: .settings-trigger-button did not accept a click within 5000 ms "
        "— it is covered by div.cdk-overlay-backdrop (host=migrated)"
    )
    error = await _fail_t2v_with(temp_db, UiSelectorDriftError(detail=detail), "task-776-typed")
    assert error["exit_code"] == 23
    assert not error["detail"].startswith("sha256:")
    assert ".settings-trigger-button" in error["detail"]
    assert "cdk-overlay-backdrop" in error["detail"]
    # A flag is a claim: retyping must not have made this retryable by side effect.
    assert error["retryable"] is False


@pytest.mark.asyncio
async def test_a_failed_download_still_records_the_media_id_on_the_queue_row(
    temp_db: DataStore,
) -> None:
    """#895: the clip is generated and billed, only the transfer died.

    The success branch records `flow_media_id` on the queue row; the failure branch did
    not, so the row stayed NULL and an MCP agent's only copy of the id was a UUID buried
    in English inside `remediation_hint`. That is unusable: the agent's recovery tool
    takes `media_id=`, and it cannot run the shell command the prose suggests.

    The generation is what costs money, and it succeeded — so the id has to survive the
    failure that comes after it.
    """
    from gflow_cli.api.video import VideoStarted
    from gflow_cli.errors import NetworkError

    media_id = "9ad33c78-5762-4cbc-bcbe-07a4c3b061c7"
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-895-download-lost",
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "a clip whose bytes never arrived"},
    )

    async def generate_then_lose_the_download(*_args: object, **kwargs: object) -> object:
        # Flow reported the media id before the download was attempted -- the whole
        # reason the id is recoverable at all.
        on_started = kwargs.get("on_started")
        if callable(on_started):
            on_started(VideoStarted(media_id=media_id, project_id="proj-1"))
        raise NetworkError(
            detail=f"the signed media URL for {media_id} dropped the connection",
            route="flow-content.google",
        )

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.generate_video.side_effect = generate_then_lose_the_download
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)
    updated = repo.get_task("task-895-download-lost")
    worker.close()

    assert updated is not None
    assert updated.status == "failed"
    assert updated.flow_media_id == media_id, (
        "the failed queue row lost the media id, so an agent cannot call "
        "gflow_download_media to recover a clip it already paid for"
    )


@pytest.mark.asyncio
async def test_a_failure_before_any_media_id_still_records_none(temp_db: DataStore) -> None:
    """The control. `update_task_status` COALESCEs, so passing None must not resurrect a
    stale id, and a task that died before Flow named anything still reports nothing."""
    error = await _fail_t2v_with(temp_db, TimeoutError("Timeout 5000ms exceeded"), "task-895-early")
    assert error["exit_code"] == 1
    repo = QueueRepository(temp_db)
    row = repo.get_task("task-895-early")
    assert row is not None
    assert row.flow_media_id is None


@pytest.mark.asyncio
async def test_a_mint_failure_reaches_an_mcp_caller_as_problem_details(
    temp_db: DataStore,
) -> None:
    """#915: it took the hashed "Unknown Error" branch; now it is typed, redacted, flagged."""
    from gflow_cli.api.recaptcha import RecaptchaError

    exc = RecaptchaError(
        "reCAPTCHA evaluate failed: Execution context was destroyed", retryable=True
    )
    error = await _fail_t2v_with(temp_db, exc, "task-915")
    assert error["type"] == "https://gflow-cli.dev/errors/recaptcha-mint"
    assert error["exit_code"] == 1
    assert not error["detail"].startswith("sha256:")
    assert "Execution context was destroyed" in error["detail"]
    assert error["retryable"] is True


@pytest.mark.asyncio
async def test_an_output_file_outside_the_output_dir_is_refused_before_generating(
    temp_db: DataStore, tmp_path: Path
) -> None:
    """#2036: the refusal has to come before the billed submit, not at relocation."""
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-outside",
        profile_name="default",
        task_type="t2v",
        payload={
            "prompt": "p",
            "aspect": "16:9",
            "out_dir": str(tmp_path / "root"),
            "output_file": str(tmp_path / "elsewhere" / "out.mp4"),
        },
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)
    updated = repo.get_task("task-outside")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.error is not None
    assert "outside the configured output directory" in str(updated.error)
    fake_client.generate_video.assert_not_called()
    assert not (tmp_path / "elsewhere").exists()
    failed = temp_db.conn.execute("SELECT mode FROM operations WHERE status='failed'").fetchall()
    assert len(failed) == 1  # a refusal is in the history, as an edit's is
    worker.close()


async def test_a_multi_count_video_checks_the_path_it_writes(
    temp_db: DataStore, tmp_path: Path
) -> None:
    """A queued video saves one clip to PATH itself, so PATH is what has to be checked."""
    (tmp_path / "out.mp4").mkdir()
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-count",
        profile_name="default",
        task_type="t2v",
        payload={
            "prompt": "p",
            "aspect": "16:9",
            "count": 2,
            "out_dir": str(tmp_path),
            "output_file": str(tmp_path / "out.mp4"),
        },
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)
    updated = repo.get_task("task-count")
    assert updated is not None
    assert updated.status == "failed"
    fake_client.generate_video.assert_not_called()
    worker.close()


@pytest.mark.asyncio
async def test_worker_relocates_output_file_across_filesystems(
    temp_db: DataStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1114: the MCP queued path moves the clip to output_file; EXDEV must not fail it."""
    import errno
    import os

    real_rename, real_replace = os.rename, os.replace

    def cross_device(real):  # only the clip crosses a mount; the DB keeps its own renames
        def fake(src, dst, *a, **k):
            if str(src).endswith(".mp4"):
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real(src, dst, *a, **k)

        return fake

    monkeypatch.setattr(os, "rename", cross_device(real_rename))
    monkeypatch.setattr(os, "replace", cross_device(real_replace))

    src = tmp_path / "dl" / "media-x.mp4"
    src.parent.mkdir()
    src.write_bytes(b"clip")
    out_file = tmp_path / "other_mount" / "out.mp4"
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-exdev",
        profile_name="default",
        task_type="t2v",
        payload={
            "prompt": "p",
            "aspect": "16:9",
            "out_dir": str(tmp_path),
            "output_file": str(out_file),
        },
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    result = _completed_video_result("media-x")
    fake_client.generate_video.return_value = VideoResult(
        status=result.status,
        local_path=src,
        project_id=result.project_id,
        flow_operation_id=result.flow_operation_id,
    )

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    updated = repo.get_task("task-exdev")
    assert updated is not None
    assert updated.status == "completed", updated.error
    assert out_file.read_bytes() == b"clip"
    assert not src.exists()
    worker.close()


@pytest.mark.asyncio
async def test_a_flow_failed_video_reads_like_the_cli(temp_db: DataStore) -> None:
    """#1201: the queue row says what CLI `video_result` says for the same outcome."""
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-t2v-flow-failed",
        profile_name="default",
        task_type="t2v",
        payload={"prompt": "a crane", "aspect": "16:9"},
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-v", title="T")
    fake_client.generate_video.return_value = VideoResult(
        status=VideoStatus(media_id="media-f", status="MEDIA_GENERATION_STATUS_FAILED"),
        local_path=None,
        project_id="project-v",
        flow_operation_id="op-f",
    )
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    updated = repo.get_task("task-t2v-flow-failed")
    assert updated is not None and updated.error is not None
    err = updated.error
    assert (err["charged"], err["next_action"], err["retryable"]) == ("maybe", "reconcile", False)
    assert err["operation_id"] == "media-f"
    # A documented type (docs/ERRORS.md), not the base class's `about:blank`.
    assert (err["type"], err["exit_code"]) == ("https://gflow-cli.dev/errors/api-error", 1)
    assert "retry" not in err["remediation_hint"]  # a billed clip is reconciled, not retried
    worker.close()


async def _run_t2i_aborted(temp_db: DataStore, task_id: str, *, after_submit: bool) -> list[str]:
    """Run one t2i task whose row `gflow cancel` aborts before or after the submit (#1198)."""
    from gflow_cli.api.dto import GenerationCheckpoint
    from gflow_cli.worker.queue import abort_task

    repo = QueueRepository(temp_db)
    repo.enqueue_task(task_id, "default", "t2i", {"prompt": "p", "aspect": "1:1", "count": 1})
    task = claim_and_release_task(repo, task_id, "worker")
    assert task is not None
    submitted: list[str] = []

    async def generate(*, project_id: str, req: object, on_checkpoint):  # type: ignore[no-untyped-def]
        if not after_submit:
            abort_task(repo, task_id)  # the CLI, from another process
        on_checkpoint(GenerationCheckpoint(phase="submit_attempted"))
        submitted.append(task_id)  # the credit gesture
        if after_submit:
            abort_task(repo, task_id)
        return FakeGeneratedImage(media_name=f"media-{task_id}")

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="T")
    fake_client.generate_image.side_effect = generate
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)
    worker.close()
    return submitted


@pytest.mark.asyncio
async def test_a_job_cancelled_before_its_submit_never_submits(temp_db: DataStore) -> None:
    submitted = await _run_t2i_aborted(temp_db, "pre", after_submit=False)

    assert submitted == []
    row = QueueRepository(temp_db).get_task("pre")
    assert row is not None and row.status == "cancelled"
    assert row.error is not None and row.error["charged"] == "no"


@pytest.mark.asyncio
async def test_a_job_abandoned_after_submit_still_records_its_media_for_reconcile(
    temp_db: DataStore,
) -> None:
    """The queue row stays `abandoned` (SEP-2663: cancelled stays cancelled); the catalog
    still records what Flow produced, which is where reconcile (#1199) looks."""
    from gflow_cli.data.repository import DataRepository

    submitted = await _run_t2i_aborted(temp_db, "post", after_submit=True)

    assert submitted == ["post"]
    row = QueueRepository(temp_db).get_task("post")
    assert row is not None
    assert (row.status, row.flow_media_id) == ("abandoned", "media-post")
    assert DataRepository(temp_db).get_asset_by_flow_media_id("default", "media-post") is not None


@pytest.mark.asyncio
async def test_a_failed_submit_gate_never_submits(temp_db: DataStore) -> None:
    """A DB fault in the #1198 gate used to fall through to the submit, so a job that
    `gflow cancel` had reported as `charged: no` could still be billed. Nothing is sent
    yet at the gate, so stopping there costs nothing."""
    locked = DataStoreError(detail="database is locked")
    with patch.object(QueueRepository, "checkpoint_before_submit", side_effect=locked):
        cancelled_first = await _run_t2i_aborted(temp_db, "pre", after_submit=False)
        not_cancelled = await _run_t2i_aborted(temp_db, "plain", after_submit=True)

    assert cancelled_first == [] and not_cancelled == []
    repo = QueueRepository(temp_db)
    pre, plain = repo.get_task("pre"), repo.get_task("plain")
    assert pre is not None and pre.status == "cancelled"
    assert plain is not None and plain.status == "failed" and plain.error is not None
    assert (plain.error["charged"], plain.error["next_action"]) == ("no", "retry")
    assert "prune" not in plain.error["remediation_hint"]  # not DataStoreError's default


async def _run_t2i_failing(
    temp_db: DataStore, task_id: str, exc: Exception, *, after_submit: bool
) -> Any:
    """Run one t2i task that raises ``exc`` before or after its submit checkpoint (#1347)."""
    from gflow_cli.api.dto import GenerationCheckpoint

    repo = QueueRepository(temp_db)
    repo.enqueue_task(task_id, "default", "t2i", {"prompt": "p", "aspect": "1:1", "count": 1})
    task = claim_and_release_task(repo, task_id, "worker")
    assert task is not None

    async def generate(*, project_id: str, req: object, on_checkpoint):  # type: ignore[no-untyped-def]
        if after_submit:
            on_checkpoint(GenerationCheckpoint(phase="submit_attempted"))
        raise exc

    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="project-abc", title="T")
    fake_client.generate_image.side_effect = generate
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)
    worker.close()
    row = repo.get_task(task_id)
    assert row is not None and row.error is not None
    return row


@pytest.mark.asyncio
async def test_redacted_mode_hashes_history_detail_while_keeping_queue_reply_readable(
    temp_db: DataStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    from gflow_cli.errors import ConfigurationError

    monkeypatch.setenv("GFLOW_CLI_HISTORY_PROMPTS", "redacted")
    reset_settings()
    detail = "Unknown mention '@Brume'. Available assets: 雪の森, Ember Finch"
    row = await _run_t2i_failing(
        temp_db, "mentions", ConfigurationError(detail=detail), after_submit=False
    )
    assert row.error["detail"] == detail
    assert row.error["exit_code"] == 11
    operation = temp_db.conn.execute(
        "SELECT error_detail FROM operations WHERE status='failed'"
    ).fetchone()
    assert operation["error_detail"] == "sha256:" + hashlib.sha256(detail.encode()).hexdigest()


@pytest.mark.asyncio
async def test_an_unexpected_error_after_the_submit_is_indeterminate_not_failed(
    temp_db: DataStore,
) -> None:
    """#1347: the cancellation path already never reports a submitted task as failed; an
    unexpected exception after the submit must not either, or a caller may pay twice."""
    row = await _run_t2i_failing(temp_db, "post", RuntimeError("poll blew up"), after_submit=True)
    assert row.status == "indeterminate"
    assert (row.error["charged"], row.error["next_action"], row.error["retryable"]) == (
        "maybe",
        "reconcile",
        False,
    )


@pytest.mark.asyncio
async def test_an_unexpected_error_before_the_submit_stays_failed(temp_db: DataStore) -> None:
    row = await _run_t2i_failing(
        temp_db, "pre1347", RuntimeError("setup blew up"), after_submit=False
    )
    assert row.status == "failed"


@pytest.mark.asyncio
async def test_a_gflow_error_after_the_checkpoint_keeps_its_own_record(temp_db: DataStore) -> None:
    """Review: the checkpoint is written before the transport call, so a typed pre-click
    error (selector drift, a WAF block) must keep its own failed / retry record."""
    from gflow_cli.errors import UiSelectorDriftError

    row = await _run_t2i_failing(
        temp_db, "typed1347", UiSelectorDriftError(detail="no editor"), after_submit=True
    )
    assert row.status == "failed"
    assert row.error["next_action"] != "reconcile"


@pytest.mark.asyncio
async def test_an_unreadable_checkpoint_fails_safe_to_indeterminate(
    temp_db: DataStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("db gone")

    monkeypatch.setattr(QueueRepository, "read_checkpoint", broken)
    row = await _run_t2i_failing(temp_db, "nockpt", RuntimeError("boom"), after_submit=False)
    assert row.status == "indeterminate"
    assert row.error["next_action"] == "reconcile"


@pytest.mark.asyncio
async def test_an_error_proven_unsent_after_the_click_stays_failed(temp_db: DataStore) -> None:
    """A guard abort reads charged no: proven unbilled, so the checkpoint does not override it."""
    from gflow_cli.errors import WireFormatError

    unsent = WireFormatError(detail="aborted in the browser")
    unsent.charged = "no"
    row = await _run_t2i_failing(temp_db, "abort1347", unsent, after_submit=True)
    assert row.status == "failed"
    assert row.error["charged"] == "no"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("project_id", "launch"),
    [("project-abc", BrowserVisibility.HEADLESS), (None, BrowserVisibility.HEADED)],
)
async def test_worker_i2i_with_only_a_local_ref_plans_the_measured_launch(
    temp_db: DataStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    project_id: str | None,
    launch: BrowserVisibility,
) -> None:
    """#1554: the MCP queued i2i with one local file in an existing project runs headless."""
    for key in ("GFLOW_CLI_FLOW_HOST", "GFLOW_CLI_TRANSPORT", "GFLOW_CLI_BROWSER_VISIBILITY"):
        monkeypatch.delenv(key, raising=False)
    reset_settings()
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"png")
    payload: dict[str, object] = {"prompt": "a cube", "count": 1, "ref_paths": [str(ref)]}
    if project_id:
        payload["project_id"] = project_id
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id=f"task-i2i-{launch}", profile_name="default", task_type="i2i", payload=payload
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="p-1", title="T")
    fake_client.generate_image.return_value = FakeGeneratedImage(media_name="media-i2i")

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client) as client_cls:
        await worker.process_task(task)

    assert client_cls.call_args.kwargs["visibility"] is launch
    worker.close()


@pytest.mark.asyncio
async def test_image_output_file_outside_out_dir_refused_before_submitting(
    temp_db: DataStore, tmp_path: Path
) -> None:
    """#2066: queued image tasks validate `output_file` against `out_dir` before generating."""
    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-img-outside",
        profile_name="default",
        task_type="t2i",
        payload={
            "prompt": "a lighthouse",
            "count": 1,
            "out_dir": str(tmp_path / "root"),
            "output_file": str(tmp_path / "elsewhere" / "img.png"),
        },
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)
    updated = repo.get_task("task-img-outside")
    assert updated is not None and updated.status == "failed"
    assert "outside the configured output directory" in str(updated.error)
    fake_client.generate_image.assert_not_called()
    assert not (tmp_path / "elsewhere").exists()
    worker.close()


@pytest.mark.asyncio
async def test_image_output_file_parent_checked_with_output_root_at_download(
    temp_db: DataStore, tmp_path: Path
) -> None:
    """#2066: if a parent symlink swaps under `out_dir` mid-run, download refuses without mkdir."""
    out_root = tmp_path / "out"
    out_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sub = out_root / "sub"
    sub.mkdir()
    out_file = sub / "img.png"

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-img-swap",
        profile_name="default",
        task_type="t2i",
        payload={
            "prompt": "a lighthouse",
            "count": 1,
            "out_dir": str(out_root),
            "output_file": str(out_file),
        },
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="proj-1", title="T")

    async def _gen_then_swap(**_kwargs: Any) -> FakeGeneratedImage:
        sub.rmdir()
        try:
            sub.symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks are not permitted here")
        return FakeGeneratedImage(media_name="media-swap-1")

    fake_client.generate_image.side_effect = _gen_then_swap
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)
    updated = repo.get_task("task-img-swap")
    assert updated is not None and updated.status == "failed"
    assert updated.error is not None and updated.error["charged"] == "maybe"
    assert "outside the configured output directory" in str(updated.error)
    fake_client.download_image.assert_not_awaited()
    assert not (outside / "img.png").exists()
    worker.close()


@pytest.mark.asyncio
async def test_image_output_file_passes_output_root_to_download_image(
    temp_db: DataStore, tmp_path: Path
) -> None:
    """#2066: queued image download gets ``output_root=out_dir`` only for explicit output_file."""
    out_root = tmp_path / "out"
    out_root.mkdir()
    out_file = out_root / "named.png"

    repo = QueueRepository(temp_db)
    task_named = repo.enqueue_task(
        task_id="task-img-named-root",
        profile_name="default",
        task_type="t2i",
        payload={
            "prompt": "a lighthouse",
            "count": 2,
            "out_dir": str(out_root),
            "output_file": str(out_file),
        },
    )
    task_default = repo.enqueue_task(
        task_id="task-img-default-root",
        profile_name="default",
        task_type="t2i",
        payload={"prompt": "a lighthouse", "count": 1, "out_dir": str(out_root)},
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    fake_client.create_project.return_value = MagicMock(project_id="proj-1", title="T")
    fake_client.generate_images_batch.return_value = [
        FakeGeneratedImage(media_name="m-root-1"),
        FakeGeneratedImage(media_name="m-root-2"),
    ]
    fake_client.generate_image.return_value = FakeGeneratedImage(media_name="m-root-3")

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task_named)
        named_calls = list(fake_client.download_image.await_args_list)
        fake_client.download_image.reset_mock()
        await worker.process_task(task_default)
        default_calls = list(fake_client.download_image.await_args_list)

    assert len(named_calls) == 2
    assert all(c.kwargs.get("output_root") == out_root for c in named_calls)
    assert len(default_calls) == 1
    assert default_calls[0].kwargs.get("output_root") is None
    worker.close()


@pytest.mark.parametrize("confinement", [True, False], ids=["confinement", "oserror"])
def test_a_refused_output_parent_after_generation_asks_to_reconcile_2066(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, confinement: bool
) -> None:
    """The run is billed by then: "fix the input and run again" would bill a second time."""
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.worker import daemon

    def _refuse(*_args: Any, **_kwargs: Any) -> None:
        if confinement:
            raise ConfigurationError(detail="escaped", next_action="fix_input")
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(daemon, "ensure_output_parent", _refuse)
    with pytest.raises(ConfigurationError) as caught:
        daemon._ensure_post_gen_output_parent(  # pyright: ignore[reportPrivateUsage]
            tmp_path / "img.png", output_root=tmp_path
        )
    assert (caught.value.charged, caught.value.resolved_next_action()) == ("maybe", "reconcile")


@pytest.mark.asyncio
async def test_worker_single_clip_move_failure_records_completed_clip_and_names_kept_path_2066(
    temp_db: DataStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2066: a move OSError after a queued t2v records the kept clip and reports billed details."""
    import errno

    from gflow_cli import paths
    from gflow_cli.data.repository import DataRepository

    staged = tmp_path / "dl" / "media-move-fail.mp4"
    staged.parent.mkdir()
    staged.write_bytes(b"clip-bytes")
    out_file = tmp_path / "dest.mp4"
    out_file.write_bytes(b"old")

    real_replace = paths.os.replace

    def fail_video_move(src: object, dst: object) -> None:
        if Path(str(src)) == staged:
            raise OSError(errno.ENOSPC, "No space left on device")
        real_replace(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(paths.os, "replace", fail_video_move)

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-move-fail",
        profile_name="default",
        task_type="t2v",
        payload={
            "prompt": "p",
            "aspect": "16:9",
            "out_dir": str(tmp_path),
            "output_file": str(out_file),
        },
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    result = _completed_video_result("media-move-fail")
    fake_client.generate_video.return_value = VideoResult(
        status=result.status,
        local_path=staged,
        project_id=result.project_id,
        flow_operation_id=result.flow_operation_id,
    )

    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client):
        await worker.process_task(task)

    updated = repo.get_task("task-move-fail")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.error is not None
    assert updated.error["charged"] == "yes"
    assert updated.error["next_action"] == "reconcile"
    assert updated.error["completed_media_ids"] == ["media-move-fail"]
    assert str(staged) in updated.error["detail"]
    assert staged.read_bytes() == b"clip-bytes"

    asset = DataRepository(temp_db).get_asset_by_flow_media_id("default", "media-move-fail")
    assert asset is not None
    assert asset.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
    assert [f.path for f in asset.local_files] == [staged.resolve()]
    ops = temp_db.conn.execute("SELECT status, error_type FROM operations").fetchall()
    assert [(r["status"], r["error_type"]) for r in ops] == [("failed", "configuration")]
    worker.close()


@pytest.mark.asyncio
async def test_worker_move_failure_with_recording_error_surfaces_billed_delivery_error_2066(
    temp_db: DataStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2066: a recording error of any kind never hides a billed move-failure delivery error."""
    import errno

    from gflow_cli import paths

    staged = tmp_path / "dl" / "media-move-rec-err.mp4"
    staged.parent.mkdir()
    staged.write_bytes(b"clip-bytes")
    out_file = tmp_path / "dest.mp4"
    out_file.write_bytes(b"old")

    real_replace = paths.os.replace

    def fail_video_move(src: object, dst: object) -> None:
        if Path(str(src)) == staged:
            raise OSError(errno.ENOSPC, "No space left on device")
        real_replace(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(paths.os, "replace", fail_video_move)

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-move-rec-err",
        profile_name="default",
        task_type="t2v",
        payload={
            "prompt": "p",
            "aspect": "16:9",
            "out_dir": str(tmp_path),
            "output_file": str(out_file),
        },
    )
    worker = FlowWorker("default", str(temp_db.path))
    fake_client = FakeFlowApiClient()
    result = _completed_video_result("media-move-rec-err")
    fake_client.generate_video.return_value = VideoResult(
        status=result.status,
        local_path=staged,
        project_id=result.project_id,
        flow_operation_id=result.flow_operation_id,
    )
    failing_recorder = MagicMock()
    failing_recorder.record_completed_video.side_effect = RuntimeError("DB write failed")

    with (
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake_client),
        patch("gflow_cli.worker.daemon.OperationRecorder", return_value=failing_recorder),
    ):
        await worker.process_task(task)

    updated = repo.get_task("task-move-rec-err")
    assert updated is not None
    assert updated.status == "failed"
    assert updated.error is not None
    assert updated.error["charged"] == "yes"
    assert updated.error["next_action"] == "reconcile"
    assert updated.error["completed_media_ids"] == ["media-move-rec-err"]
    assert str(staged) in updated.error["detail"]
    worker.close()
