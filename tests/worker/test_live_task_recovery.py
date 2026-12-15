"""Startup recovery must leave live tasks alone across processes (#2050).

A task claimed by a running FlowWorker or MCP server (including wait=false
detached runs) holds a per-task kernel file lock for the lifetime of the job.
``recover_processing`` skips locked rows and settles only rows whose owner has
exited or crashed. Reaching ``completed`` also clears any prior recovery error.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gflow_cli.api.dto import GeneratedImage, GenerationCheckpoint
from gflow_cli.data.store import DataStore
from gflow_cli.mcp import image_tools, tasks_extension, tools
from gflow_cli.worker.daemon import FlowWorker
from gflow_cli.worker.queue import QueueRepository, abort_task, recover_processing

_IMAGE = GeneratedImage(
    media_name="media-live-1",
    workflow_id="wf-live-1",
    seed=1,
    prompt="a lighthouse",
    model_name_type="NARWHAL",
    aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
    fife_url="https://flow-content.google/image/live",
    dimensions=(768, 1376),
)


@pytest.fixture()
def db(tmp_path: Path) -> Iterator[DataStore]:
    store = DataStore.open(tmp_path / "gflow.db")
    store.conn.execute(
        "INSERT INTO profiles(name, profile_dir, first_seen_at) "
        "VALUES ('default', '/profiles/default', '2026-12-13T00:00:00Z')"
    )
    store.conn.commit()
    try:
        yield store
    finally:
        store.close()


class _BlockingFlowClient:
    """Minimal FlowApiClient stub that pauses before or after submit."""

    def __init__(
        self,
        *,
        entered: asyncio.Event,
        release: asyncio.Event,
        pause_before_submit: bool = False,
    ) -> None:
        self._entered = entered
        self._release = release
        self._pause_before_submit = pause_before_submit
        self.submit_count = 0

    async def __aenter__(self) -> _BlockingFlowClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def get_or_create_default_project(self) -> MagicMock:
        return MagicMock(project_id="proj-live", title="Live", title_warnings=list)

    async def create_project(self, _name: str | None = None, **_: Any) -> MagicMock:
        return MagicMock(project_id="proj-live", title="Live", title_warnings=list)

    async def generate_images_batch(
        self,
        *,
        on_checkpoint: Any = None,
        **_: Any,
    ) -> list[GeneratedImage]:
        if self._pause_before_submit:
            self._entered.set()
            await self._release.wait()
        if on_checkpoint is not None:
            on_checkpoint(GenerationCheckpoint(phase="submit_attempted"))
        self.submit_count += 1
        if not self._pause_before_submit:
            self._entered.set()
            await self._release.wait()
        if on_checkpoint is not None:
            on_checkpoint(
                GenerationCheckpoint(
                    phase="remote_started",
                    media_ids=(_IMAGE.media_name,),
                    workflow_ids=(_IMAGE.workflow_id or "",),
                )
            )
        return [_IMAGE]

    async def generate_image(self, **kwargs: Any) -> GeneratedImage:
        return (await self.generate_images_batch(**kwargs))[0]

    async def download_image(self, _image: GeneratedImage, out_path: Path) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"png")
        return out_path


def test_completed_status_clears_prior_recovery_error(db: DataStore) -> None:
    repo = QueueRepository(db)
    repo.enqueue_task("t-clear", "default", "t2i", {"prompt": "x"})
    assert repo.claim_task("t-clear", "worker:default:1") is not None
    repo.update_checkpoint(
        "t-clear", claimant="worker:default:1", phase="submit_attempted", may_have_spent=True
    )
    assert recover_processing(repo, "default") == {"failed": 0, "indeterminate": 1}

    indeterminate = repo.get_task("t-clear")
    assert indeterminate is not None
    assert indeterminate.status == "indeterminate"
    assert indeterminate.error is not None

    repo.update_task_status("t-clear", status="completed", flow_media_id="m-done")

    completed = repo.get_task("t-clear")
    assert completed is not None
    assert completed.status == "completed"
    assert completed.flow_media_id == "m-done"
    assert completed.error is None


def test_completed_status_still_preserves_abandoned_record(db: DataStore) -> None:
    """SEP-2663 (#1198/#1199): an aborted task keeps its status and error record."""
    repo = QueueRepository(db)
    repo.enqueue_task("t-abandoned", "default", "t2i", {"prompt": "x"})
    assert repo.claim_task("t-abandoned", "worker:default:1") is not None
    repo.update_checkpoint(
        "t-abandoned", claimant="worker:default:1", phase="submit_attempted", may_have_spent=True
    )
    outcome = abort_task(repo, "t-abandoned")
    assert outcome is not None and outcome.state == "abandoned"

    repo.update_task_status("t-abandoned", status="completed", flow_media_id="m-late")

    abandoned = repo.get_task("t-abandoned")
    assert abandoned is not None
    assert abandoned.status == "abandoned"
    assert abandoned.flow_media_id == "m-late"
    assert abandoned.error is not None


async def test_worker_loop_protects_live_presubmit_task_from_recovery(
    db: DataStore, tmp_path: Path
) -> None:
    repo = QueueRepository(db)
    repo.enqueue_task("t-worker-live", "default", "t2i", {"prompt": "a cat", "project_id": "p1"})

    entered = asyncio.Event()
    release = asyncio.Event()
    fake = _BlockingFlowClient(entered=entered, release=release, pause_before_submit=True)

    worker = FlowWorker("default", str(db.path))
    try:
        with (
            patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake),
            patch(
                "gflow_cli.worker.daemon.get_settings",
                return_value=MagicMock(
                    profile_subdir=lambda _: tmp_path / "profile_default",
                    headless=True,
                    transport=None,
                    output_dir=tmp_path / "out",
                    max_credits=None,
                    history_prompts="omit",
                ),
            ),
        ):
            loop_task = asyncio.create_task(worker.start())
            await asyncio.wait_for(entered.wait(), timeout=5)

            with DataStore.open(db.path) as recovery_store:
                counts = recover_processing(QueueRepository(recovery_store), "default")
            assert counts == {"failed": 0, "indeterminate": 0}
            mid = repo.get_task("t-worker-live")
            assert mid is not None
            assert mid.status == "processing"
            assert mid.error is None

            release.set()
            worker.stop()
            await asyncio.wait_for(loop_task, timeout=5)
    finally:
        worker.close()

    done = repo.get_task("t-worker-live")
    assert done is not None
    assert done.status == "completed"
    assert done.error is None
    assert fake.submit_count == 1


async def test_mcp_detached_run_is_protected_from_recovery(db: DataStore, tmp_path: Path) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    fake = _BlockingFlowClient(entered=entered, release=release, pause_before_submit=False)

    with (
        patch("gflow_cli.mcp.tools._resolve_and_validate_profile", return_value="default"),
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake),
        patch(
            "gflow_cli.mcp.tools.get_settings",
            return_value=MagicMock(
                resolved_db_path=lambda: db.path,
                profile_subdir=lambda _: tmp_path / "profile_default",
                timeout_seconds=30,
            ),
        ),
        patch(
            "gflow_cli.worker.daemon.get_settings",
            return_value=MagicMock(
                profile_subdir=lambda _: tmp_path / "profile_default",
                headless=True,
                transport=None,
                output_dir=tmp_path / "out",
                max_credits=None,
                history_prompts="omit",
            ),
        ),
        patch.object(tools._rate_limiter, "acquire", AsyncMock(return_value=True)),
    ):
        reply = await image_tools.gflow_generate_image(prompt="a lighthouse", wait=False)
        task_id = reply["task_id"]
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)

            with DataStore.open(db.path) as recovery_store:
                counts = recover_processing(QueueRepository(recovery_store), "default")
            assert counts == {"failed": 0, "indeterminate": 0}

            running = QueueRepository(db).get_task(task_id)
            assert running is not None
            assert running.status == "processing"
            assert running.error is None

            release.set()
            detached = tasks_extension.DETACHED.get(task_id)
            if detached is not None:
                await asyncio.wait_for(detached, timeout=5)
        finally:
            release.set()
            tasks_extension.DETACHED.clear()

    done = QueueRepository(db).get_task(task_id)
    assert done is not None
    assert done.status == "completed"
    assert done.error is None


async def test_mcp_wait_true_run_is_protected_from_recovery(db: DataStore, tmp_path: Path) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    fake = _BlockingFlowClient(entered=entered, release=release, pause_before_submit=True)

    with (
        patch("gflow_cli.mcp.tools._resolve_and_validate_profile", return_value="default"),
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=fake),
        patch(
            "gflow_cli.mcp.tools.get_settings",
            return_value=MagicMock(
                resolved_db_path=lambda: db.path,
                profile_subdir=lambda _: tmp_path / "profile_default",
                timeout_seconds=30,
            ),
        ),
        patch(
            "gflow_cli.worker.daemon.get_settings",
            return_value=MagicMock(
                profile_subdir=lambda _: tmp_path / "profile_default",
                headless=True,
                transport=None,
                output_dir=tmp_path / "out",
                max_credits=None,
                history_prompts="omit",
            ),
        ),
        patch.object(tools._rate_limiter, "acquire", AsyncMock(return_value=True)),
    ):
        call_task = asyncio.create_task(
            image_tools.gflow_generate_image(prompt="a lantern", wait=True)
        )
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)

            with DataStore.open(db.path) as recovery_store:
                counts = recover_processing(QueueRepository(recovery_store), "default")
            assert counts == {"failed": 0, "indeterminate": 0}

            release.set()
            result = await asyncio.wait_for(call_task, timeout=5)
        finally:
            release.set()

    assert result["status"] == "completed", result
    done = QueueRepository(db).get_task(result["task_id"])
    assert done is not None
    assert done.status == "completed"
    assert done.error is None


def test_recovery_settles_dead_row_while_skipping_live_row(db: DataStore) -> None:
    """In a mixed queue, recovery settles orphaned rows and leaves locked rows untouched."""
    from gflow_cli.worker.task_lock import task_lock_path, try_task_lock

    repo = QueueRepository(db)
    repo.enqueue_task("t-live", "default", "t2i", {"prompt": "alive"})
    repo.enqueue_task("t-dead", "default", "t2i", {"prompt": "crashed"})
    assert repo.claim_task("t-dead", "worker:default:dead") is not None

    with try_task_lock(db.path, "t-live") as lock:
        assert lock is not None
        assert repo.claim_task("t-live", "worker:default:live") is not None

        counts = recover_processing(repo, "default")
        assert counts == {"failed": 1, "indeterminate": 0}

        live = repo.get_task("t-live")
        dead = repo.get_task("t-dead")
        assert live is not None and live.status == "processing"
        assert dead is not None and dead.status == "failed"

    # Lock files remain named after release (avoiding POSIX unlink/inode races)
    # and can immediately be re-acquired by subsequent callers.
    assert task_lock_path(db.path, "t-live").exists()
    assert task_lock_path(db.path, "t-dead").exists()
    with try_task_lock(db.path, "t-live") as reacquired:
        assert reacquired is not None


def test_task_lock_propagates_non_contention_oserror(db: DataStore) -> None:
    """Non-contention I/O failures (e.g. EFBIG on sentinel write) propagate and release state."""
    import errno
    import os

    from gflow_cli.worker.task_lock import TaskLock, try_task_lock

    with (
        patch.object(os, "write", side_effect=OSError(errno.EFBIG, "file too large")),
        pytest.raises(OSError) as exc_info,
    ):
        TaskLock.try_acquire(db.path, "t-efbig")
    assert exc_info.value.errno == errno.EFBIG

    # The in-process registry must not stay poisoned after an I/O failure.
    with try_task_lock(db.path, "t-efbig") as lock:
        assert lock is not None


_LIVE_HOLDER_CHILD = """\
import sys
import time
from pathlib import Path

from gflow_cli.data.store import DataStore
from gflow_cli.worker.queue import QueueRepository

db_path, ready_path = Path(sys.argv[1]), Path(sys.argv[2])
store = DataStore.open(db_path)
try:
    repo = QueueRepository(store)
    with repo.hold_next_pending("default", claimant="worker:default:child") as task:
        assert task is not None, "expected pending task"
        ready_path.write_text(task.task_id, encoding="utf-8")
        time.sleep(60)
finally:
    store.close()
"""


def test_cross_process_lock_skips_live_owner_and_settles_after_crash(
    db: DataStore, tmp_path: Path
) -> None:
    repo = QueueRepository(db)
    repo.enqueue_task("t-subproc", "default", "t2i", {"prompt": "x"})

    child_script = tmp_path / "hold_child.py"
    ready_file = tmp_path / "ready.txt"
    child_script.write_text(_LIVE_HOLDER_CHILD, encoding="utf-8")

    proc = subprocess.Popen(
        [sys.executable, str(child_script), str(db.path), str(ready_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # Wait until the child has claimed the row and holds its per-task lock.
        import time

        deadline = time.monotonic() + 30.0
        while not ready_file.exists():
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=5)
                pytest.fail(
                    f"child exited early ({proc.returncode}): stdout={out!r} stderr={err!r}"
                )
            assert time.monotonic() < deadline, "timed out waiting for child to claim task"
            time.sleep(0.05)

        assert ready_file.read_text(encoding="utf-8").strip() == "t-subproc"

        # While the child process is alive, startup recovery must leave the row alone.
        counts_live = recover_processing(repo, "default")
        assert counts_live == {"failed": 0, "indeterminate": 0}
        live_task = repo.get_task("t-subproc")
        assert live_task is not None
        assert live_task.status == "processing"

        # Simulate a hard crash: OS releases the kernel lock on process death.
        proc.kill()
        proc.wait(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=15)

    # Windows can release a terminated process's byte-range lock shortly after
    # wait() returns; keep probing until that OS cleanup is visible.
    deadline = time.monotonic() + 5.0
    counts_dead = {"failed": 0, "indeterminate": 0}
    while counts_dead == {"failed": 0, "indeterminate": 0} and time.monotonic() < deadline:
        counts_dead = recover_processing(repo, "default")
        if counts_dead == {"failed": 0, "indeterminate": 0}:
            time.sleep(0.1)
    assert counts_dead == {"failed": 1, "indeterminate": 0}
    settled = repo.get_task("t-subproc")
    assert settled is not None
    assert settled.status == "failed"
    assert settled.error is not None
    assert settled.error["charged"] == "no"
