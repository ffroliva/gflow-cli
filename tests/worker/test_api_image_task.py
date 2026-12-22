from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest

from gflow_cli import telemetry
from gflow_cli.config import Settings
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import ConfigurationError
from gflow_cli.mcp import tasks_extension
from gflow_cli.mcp.tools import task_payload
from gflow_cli.services.image_ports import GEMINI_PROFILE, ImageResult
from gflow_cli.worker import codec
from gflow_cli.worker.daemon import FlowWorker
from gflow_cli.worker.queue import QueueRepository, QueueTask, abort_task
from tests.mcp.openai_fakes import PNG
from tests.worker.queue_helpers import claim_and_release_task


class _FakeProvider:
    def __init__(self, results: list[ImageResult | Exception], db_path: Path, task_id: str):
        self.results = iter(results)
        self.calls = 0
        self.checkpoints: list[tuple[str | None, bool | None]] = []
        self.media_ids: list[list[str]] = []  # the row's media ids while each call runs
        self.db_path = db_path
        self.task_id = task_id

    async def generate(self, _call: Any) -> ImageResult:
        self.calls += 1
        with DataStore.open(self.db_path) as store:
            checkpoint = QueueRepository(store).read_checkpoint(self.task_id)
            self.checkpoints.append((checkpoint.get("phase"), checkpoint.get("may_have_spent")))
            self.media_ids.append(list(checkpoint.get("media_ids") or ()))
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


def _queue_task(db_path: Path, *, count: int = 1):
    with DataStore.open(db_path) as store:
        repo = QueueRepository(store)
        DataRepository(store).upsert_profile(GEMINI_PROFILE, db_path.parent / "profile_gemini.api")
        return repo.enqueue_task(
            task_id="api-image",
            profile_name=GEMINI_PROFILE,
            task_type="t2i",
            payload={"provider": "gemini", "prompt": "a red boat", "count": count},
        )


async def _run_claimed(worker: FlowWorker, task: QueueTask) -> None:
    with worker.repo.hold_task(task.task_id, task.claimant or "test-worker") as claimed:
        assert claimed is not None
        await worker.run_task(claimed)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        home=tmp_path / "home",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "gflow.db",
    )


@pytest.mark.asyncio
async def test_worker_api_path_checkpoints_before_each_call_and_records_api_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    task = _queue_task(settings.resolved_db_path(), count=2)
    assert task is not None
    provider = _FakeProvider(
        [
            ImageResult(PNG, "image/png", "interaction-1", {}),
            ImageResult(PNG, "image/png", "interaction-2", {}),
        ],
        settings.resolved_db_path(),
        task.task_id,
    )
    monkeypatch.setattr("gflow_cli.worker.api_image_task.get_settings", lambda: settings)
    monkeypatch.setattr("gflow_cli.worker.api_image_task.gemini_image_provider", lambda _: provider)
    transports: list[str] = []
    monkeypatch.setattr(telemetry, "note_transport", transports.append)
    worker = FlowWorker(GEMINI_PROFILE, str(settings.resolved_db_path()))
    try:
        with patch(
            "gflow_cli.worker.daemon.FlowApiClient", side_effect=AssertionError("Flow client built")
        ):
            await _run_claimed(worker, task)
        row = worker.repo.get_task(task.task_id)
        assert row is not None and row.status == "completed"
        assert row.flow_media_id is not None
        assert not settings.profile_subdir(GEMINI_PROFILE).exists()
        assert provider.calls == 2
        assert provider.checkpoints == [("submit_attempted", True), ("submit_attempted", True)]
        assert transports == ["api"]
    finally:
        worker.close()


@pytest.mark.asyncio
async def test_mcp_completed_gemini_task_keeps_saved_path_when_catalog_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.data.recorder import OperationRecorder

    settings = _settings(tmp_path)
    task = _queue_task(settings.resolved_db_path())
    assert task is not None

    def fail_catalog(self: OperationRecorder, **_kwargs: Any) -> None:
        raise OSError("catalog unavailable")

    monkeypatch.setattr(OperationRecorder, "add_api_image", fail_catalog)
    monkeypatch.setattr("gflow_cli.worker.api_image_task.get_settings", lambda: settings)
    monkeypatch.setattr(
        "gflow_cli.worker.api_image_task.gemini_image_provider",
        lambda _: _FakeProvider(
            [ImageResult(PNG, "image/png", "interaction-1", {})],
            settings.resolved_db_path(),
            task.task_id,
        ),
    )
    worker = FlowWorker(GEMINI_PROFILE, str(settings.resolved_db_path()))
    try:
        await _run_claimed(worker, task)
        completed = worker.repo.get_task(task.task_id)
        assert completed is not None and completed.status == "completed"
        reply = task_payload(GEMINI_PROFILE, task.task_id, settings.resolved_db_path())
        saved_path = next(
            warning["path"]
            for warning in completed.checkpoint["result_warnings"]
            if warning.get("type") == "catalog_not_updated"
        )
        assert reply["files"] == [saved_path]
    finally:
        worker.close()


@pytest.mark.asyncio
async def test_cancel_during_api_call_is_indeterminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    task = _queue_task(settings.resolved_db_path())
    assert task is not None
    entered = asyncio.Event()

    class HangingProvider:
        async def generate(self, _call: Any) -> ImageResult:
            entered.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    monkeypatch.setattr("gflow_cli.worker.api_image_task.get_settings", lambda: settings)
    monkeypatch.setattr(
        "gflow_cli.worker.api_image_task.gemini_image_provider", lambda _: HangingProvider()
    )
    worker = FlowWorker(GEMINI_PROFILE, str(settings.resolved_db_path()))
    try:
        run = asyncio.create_task(_run_claimed(worker, task))
        await entered.wait()
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run
        row = worker.repo.get_task(task.task_id)
        assert row is not None and row.status == "indeterminate"
        assert row.error is not None and row.error["charged"] == "maybe"
        reply = task_payload(GEMINI_PROFILE, task.task_id, settings.resolved_db_path())
        guidance = str(reply["error"])
        assert "Google AI Studio" in guidance and "usage" in guidance
        assert "Flow project" not in guidance
        # The row is settled, as on a `gflow serve` shutdown: no lock file is left behind.
        from gflow_cli.worker.task_lease import task_lease

        assert not task_lease(worker.db_path, task.task_id).lock_path.exists()
    finally:
        worker.close()


@pytest.mark.asyncio
async def test_cancel_whose_row_could_not_be_settled_releases_its_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled process releases its lease even when its row remains processing."""
    from gflow_cli.worker.task_lease import task_lease

    settings = _settings(tmp_path)
    task = _queue_task(settings.resolved_db_path())
    assert task is not None
    entered = asyncio.Event()

    class HangingProvider:
        async def generate(self, _call: Any) -> ImageResult:
            entered.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    monkeypatch.setattr("gflow_cli.worker.api_image_task.get_settings", lambda: settings)
    monkeypatch.setattr(
        "gflow_cli.worker.api_image_task.gemini_image_provider", lambda _: HangingProvider()
    )
    worker = FlowWorker(GEMINI_PROFILE, str(settings.resolved_db_path()))
    monkeypatch.setattr(worker, "settle_cancelled", lambda *_a, **_k: None)
    try:
        run = asyncio.create_task(_run_claimed(worker, task))
        await entered.wait()
        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run
        row = worker.repo.get_task(task.task_id)
        assert row is not None and row.status == "processing"
        assert not task_lease(worker.db_path, task.task_id).lock_path.exists()
    finally:
        worker.close()


@pytest.mark.asyncio
async def test_partial_api_failure_keeps_first_id_and_failure_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    task = _queue_task(settings.resolved_db_path(), count=2)
    assert task is not None
    provider = _FakeProvider(
        [
            ImageResult(PNG, "image/png", "interaction-1", {}),
            ConfigurationError(
                detail="model refused",
                route="gemini:interactions",
                charged="no",
                next_action="fix_input",
            ),
        ],
        settings.resolved_db_path(),
        task.task_id,
    )
    monkeypatch.setattr("gflow_cli.worker.api_image_task.get_settings", lambda: settings)
    monkeypatch.setattr("gflow_cli.worker.api_image_task.gemini_image_provider", lambda _: provider)
    worker = FlowWorker(GEMINI_PROFILE, str(settings.resolved_db_path()))
    try:
        await _run_claimed(worker, task)
        row = worker.repo.get_task(task.task_id)
        assert row is not None and row.status == "failed"
        assert row.flow_media_id is not None
        assert row.error is not None
        # Image 1 was billed: the row says so, and keeps the fix_input advice.
        assert row.error["charged"] == "yes"
        assert row.error["next_action"] == "fix_input"
        assert row.error["partial"] is True
        assert row.error["returned"] == 1
        assert row.error["media_ids"] == [row.flow_media_id]
        assert row.checkpoint is not None
        assert row.checkpoint["may_have_spent"] is True
        assert row.checkpoint["media_ids"] == [row.flow_media_id]
        # While call 2 runs, the row already holds image 1 and says it may have spent.
        assert provider.checkpoints[1] == ("submit_attempted", True)
        assert provider.media_ids == [[], [row.flow_media_id]]
        # Some images saved, a later call failed: the CLI exits 80 there (#1477).
        assert row.error["exit_code"] == 80
        reply = task_payload(GEMINI_PROFILE, task.task_id, settings.resolved_db_path())
        assert reply["error"]["exit_code"] == 80
    finally:
        worker.close()


async def _run_with(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    results: list[ImageResult | Exception],
    *,
    count: int = 1,
    before_run: Any = None,
    provider_cls: type[_FakeProvider] = _FakeProvider,
) -> tuple[_FakeProvider, Any]:
    """Run one queued Gemini job against a fake provider; returns the provider and row."""
    settings = _settings(tmp_path)
    task = _queue_task(settings.resolved_db_path(), count=count)
    assert task is not None
    provider = provider_cls(results, settings.resolved_db_path(), task.task_id)
    monkeypatch.setattr("gflow_cli.worker.api_image_task.get_settings", lambda: settings)
    monkeypatch.setattr("gflow_cli.worker.api_image_task.gemini_image_provider", lambda _: provider)
    worker = FlowWorker(GEMINI_PROFILE, str(settings.resolved_db_path()))
    try:
        with worker.repo.hold_task(task.task_id, "test-worker") as claimed:
            if claimed is not None:
                if before_run is not None:
                    before_run(worker, provider)
                with contextlib.suppress(Exception):  # the row is what is under test
                    await worker.run_task(claimed)
        return provider, worker.repo.get_task(task.task_id)
    finally:
        worker.close()


@pytest.mark.asyncio
async def test_cancel_after_claim_never_calls_gemini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cancel(worker: FlowWorker, _provider: _FakeProvider) -> None:
        assert abort_task(worker.repo, "api-image") is not None

    provider, row = await _run_with(
        tmp_path, monkeypatch, [ImageResult(PNG, "image/png", "i-1", {})], before_run=cancel
    )
    assert provider.calls == 0
    assert row is not None and row.status == "cancelled"
    assert row.error is not None and row.error["charged"] == "no"


@pytest.mark.asyncio
async def test_cancel_after_first_image_skips_second_call_and_keeps_its_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class CancelDuringFirstCall(_FakeProvider):
        async def generate(self, call: Any) -> ImageResult:
            result = await super().generate(call)
            with DataStore.open(self.db_path) as store:
                assert abort_task(QueueRepository(store), self.task_id) is not None
            return result

    provider, row = await _run_with(
        tmp_path,
        monkeypatch,
        [ImageResult(PNG, "image/png", "i-1", {}), ImageResult(PNG, "image/png", "i-2", {})],
        count=2,
        provider_cls=CancelDuringFirstCall,
    )
    assert provider.calls == 1
    assert row is not None and row.status == "abandoned"
    assert row.error is not None and row.error["charged"] != "no"
    assert row.checkpoint is not None and len(row.checkpoint["media_ids"]) == 1
    assert row.flow_media_id == row.checkpoint["media_ids"][0]  # the partial write's id


@pytest.mark.asyncio
async def test_abandoned_row_records_the_saved_image_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The settled status stays; the id lands for reconcile, as on the Flow path (#1199).
    class AbandonDuringCall(_FakeProvider):
        async def generate(self, call: Any) -> ImageResult:
            result = await super().generate(call)
            with DataStore.open(self.db_path) as store:
                assert abort_task(QueueRepository(store), self.task_id) is not None
            return result

    _provider, row = await _run_with(
        tmp_path,
        monkeypatch,
        [ImageResult(PNG, "image/png", "i-1", {})],
        provider_cls=AbandonDuringCall,
    )
    assert row is not None and row.status == "abandoned"
    assert row.checkpoint is not None
    assert row.flow_media_id == row.checkpoint["media_ids"][0]


@pytest.mark.asyncio
async def test_gate_db_fault_after_a_saved_image_is_reconcile_on_the_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def break_second_gate(worker: FlowWorker, _provider: _FakeProvider) -> None:
        real = worker.repo.checkpoint_before_submit
        calls = 0

        def gate(*args: Any, **kwargs: Any) -> bool:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise sqlite3.OperationalError("database is locked")
            return real(*args, **kwargs)

        monkeypatch.setattr(worker.repo, "checkpoint_before_submit", gate)

    provider, row = await _run_with(
        tmp_path,
        monkeypatch,
        [ImageResult(PNG, "image/png", "i-1", {}), ImageResult(PNG, "image/png", "i-2", {})],
        count=2,
        before_run=break_second_gate,
    )
    assert provider.calls == 1
    assert row is not None and row.status == "failed"
    assert row.error is not None and row.error["partial"] is True
    assert (row.error["charged"], row.error["next_action"]) == ("yes", "reconcile")
    assert row.error["retryable"] is False
    assert row.error["remediation_hint"] == (
        "1 of 2 images were billed and saved; ask only for the missing ones."
    )


@pytest.mark.asyncio
async def test_submit_gate_db_fault_sends_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def break_gate(worker: FlowWorker, _provider: _FakeProvider) -> None:
        def fail(*_a: Any, **_k: Any) -> bool:
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(worker.repo, "checkpoint_before_submit", fail)

    provider, row = await _run_with(
        tmp_path, monkeypatch, [ImageResult(PNG, "image/png", "i-1", {})], before_run=break_gate
    )
    assert provider.calls == 0
    assert row is not None and row.status == "failed"
    assert row.error is not None
    assert (row.error["charged"], row.error["next_action"]) == ("no", "retry")
    assert "Flow" not in row.error["remediation_hint"]  # Gemini jobs pass this gate too


@pytest.mark.asyncio
async def test_runtime_error_after_first_call_is_not_recorded_uncharged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, row = await _run_with(
        tmp_path,
        monkeypatch,
        [ImageResult(PNG, "image/png", "i-1", {}), RuntimeError("socket closed")],
        count=2,
    )
    assert provider.calls == 2
    assert row is not None and row.status == "failed" and row.flow_media_id is not None
    assert row.error is not None and row.error["partial"] is True
    assert (row.error["charged"], row.error["next_action"]) == ("yes", "reconcile")
    assert "RuntimeError" in row.error["detail"]  # the fault, not a cancellation


@pytest.mark.asyncio
async def test_api_error_detail_is_scrubbed_in_stored_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "ya29.a0AfH6SMBsecretsecretsecretsecretsecret"
    refused = ConfigurationError(
        detail=f"upstream said Authorization: Bearer {secret}",
        route="gemini:interactions",
        charged="no",
        next_action="fix_input",
    )
    _provider, row = await _run_with(tmp_path, monkeypatch, [refused])
    assert row is not None and row.status == "failed"
    assert row.error is not None
    assert secret not in json.dumps(row.error)


def _strand_gemini_row(settings: Settings, task_id: str) -> None:
    """A claimed Gemini row whose checkpoint reached the submit, as a dead worker leaves it."""
    from gflow_cli.worker.queue import make_checkpoint_document

    with DataStore.open(settings.resolved_db_path()) as store:
        DataRepository(store).upsert_profile(
            GEMINI_PROFILE, settings.profile_subdir(GEMINI_PROFILE)
        )
        repo = QueueRepository(store)
        repo.enqueue_task(
            task_id=task_id,
            profile_name=GEMINI_PROFILE,
            task_type="t2i",
            payload={"provider": "gemini", "prompt": "a red boat"},
        )
        claimed = claim_and_release_task(repo, task_id, claimant="dead-worker")
        assert claimed is not None
        repo.write_checkpoint(
            claimed.task_id,
            make_checkpoint_document(
                claimant="dead-worker",
                phase="submit_attempted",
                may_have_spent=True,
                project_id=None,
            ),
        )


async def _start_serve(settings: Settings, monkeypatch: pytest.MonkeyPatch, task_id: str) -> Any:
    """Run `gflow serve` startup recovery once and return the row it leaves."""
    from fastapi import FastAPI

    from gflow_cli.ui import app as ui_app

    class IdleWorker:
        def __init__(self, profile_name: str, _db_path: str):
            self.profile_name = profile_name
            self.stopped = asyncio.Event()

        async def start(self) -> None:
            await self.stopped.wait()

        def stop(self) -> None:
            self.stopped.set()

        def close(self) -> None:
            pass

    monkeypatch.setattr(ui_app, "get_settings", lambda: settings)
    monkeypatch.setattr(ui_app, "FlowWorker", IdleWorker)
    async with ui_app.lifespan(FastAPI()):
        with DataStore.open(settings.resolved_db_path()) as store:
            return QueueRepository(store).get_task(task_id)


@pytest.mark.asyncio
async def test_startup_recovers_stranded_gemini_api_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    _strand_gemini_row(settings, "stranded-api")
    recovered = await _start_serve(settings, monkeypatch, "stranded-api")
    assert recovered is not None and recovered.status == "indeterminate"
    assert recovered.error is not None and recovered.error["charged"] == "maybe"


@pytest.mark.asyncio
async def test_startup_recovery_leaves_a_gemini_row_whose_job_holds_its_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process is still running the job: its row is not settled under it."""
    from gflow_cli.worker.task_lease import task_lease

    settings = _settings(tmp_path)
    _strand_gemini_row(settings, "running-api")
    with task_lease(settings.resolved_db_path(), "running-api"):
        row = await _start_serve(settings, monkeypatch, "running-api")
    assert row is not None and row.status == "processing"


@pytest.mark.asyncio
async def test_startup_recovery_settles_a_gemini_row_whose_lease_was_freed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash frees the lease and leaves its lock file behind: the row is settled."""
    from gflow_cli.worker.task_lease import task_lease

    settings = _settings(tmp_path)
    _strand_gemini_row(settings, "crashed-api")
    with task_lease(settings.resolved_db_path(), "crashed-api") as lease:
        assert lease.lock_path.exists()
    row = await _start_serve(settings, monkeypatch, "crashed-api")
    assert row is not None and row.status == "indeterminate"


@pytest.mark.asyncio
async def test_worker_holds_the_task_lease_while_the_api_job_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.worker.task_lease import task_lease

    held: list[bool] = []

    class ProbingProvider(_FakeProvider):
        async def generate(self, call: Any) -> ImageResult:
            probe = task_lease(self.db_path, self.task_id)
            free = probe.try_acquire()
            if free:
                probe.release()
            held.append(not free)
            return await super().generate(call)

    _, row = await _run_with(
        tmp_path,
        monkeypatch,
        [ImageResult(PNG, "image/png", "interaction-1", {})],
        provider_cls=ProbingProvider,
    )
    assert held == [True]
    assert row is not None and row.status == "completed"
    after = task_lease(_settings(tmp_path).resolved_db_path(), "api-image")
    assert after.try_acquire()  # released when the job ends
    after.release()


# A second process holding one task's lease. Its home differs from this process's, so
# both must find the lock from the shared database alone.
_HOLDER = (
    "import sys\n"
    "from pathlib import Path\n"
    "from gflow_cli.worker.task_lease import task_lease\n"
    "task_lease(Path(sys.argv[1]), sys.argv[2]).acquire()\n"
    "print('held', flush=True)\n"
    "sys.stdin.read()\n"
)


@contextlib.contextmanager
def _held_by_another_process(tmp_path: Path, db_path: Path, task_id: str):
    env = {**os.environ, "GFLOW_CLI_HOME": str(tmp_path / "other-home")}
    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(db_path), task_id],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "held"
        yield proc
    finally:
        proc.kill()  # only the process this test started
        proc.wait(timeout=30)


def test_task_lease_follows_the_database_not_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.worker.task_lease import task_lease

    db_path = tmp_path / "shared" / "gflow.db"
    paths = []
    for home in ("home-a", "home-b"):
        settings = Settings(_env_file=None, home=tmp_path / home)
        monkeypatch.setattr("gflow_cli.profile_lease.get_settings", lambda s=settings: s)
        monkeypatch.setattr("gflow_cli.worker.api_image_task.get_settings", lambda s=settings: s)
        paths.append(task_lease(db_path, "api-image").lock_path)
    assert paths[0] == paths[1]
    assert paths[0].parent.parent == db_path.parent


def test_task_lease_is_allowed_under_gemini_profile_named_database_parent(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "profile_gemini.api" / "gflow.db"
    with DataStore.open(db_path) as store:
        store.conn.execute(
            "INSERT INTO profiles(name, profile_dir, first_seen_at) VALUES (?, ?, ?)",
            ("default", str(tmp_path / "profile_default"), "2026-12-15T00:00:00Z"),
        )
        repo = QueueRepository(store)
        repo.enqueue_task("api-image", "default", "t2i", {"prompt": "x"})

        with repo.hold_task("api-image", "worker") as task:
            assert task is not None
            assert task.status == "processing"


@pytest.mark.asyncio
async def test_startup_recovery_leaves_a_row_held_by_another_process_until_it_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.worker.task_lease import task_lease

    settings = _settings(tmp_path)
    db_path = settings.resolved_db_path()
    _strand_gemini_row(settings, "other-process")
    lock_path = task_lease(db_path, "other-process").lock_path
    with _held_by_another_process(tmp_path, db_path, "other-process") as holder:
        row = await _start_serve(settings, monkeypatch, "other-process")
        assert row is not None and row.status == "processing"
        assert lock_path.exists()  # a held lock is never removed
        holder.kill()
        holder.wait(timeout=30)
    for _ in range(50):  # Windows may free a dead process's lock a moment late
        row = await _start_serve(settings, monkeypatch, "other-process")
        if row is None or row.status != "processing":
            break
        await asyncio.sleep(0.1)
    assert row is not None and row.status == "indeterminate"
    assert not lock_path.exists()


@pytest.mark.asyncio
async def test_api_job_does_not_wait_for_a_lease_held_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A held lease leaves the pending task alone without waiting or submitting."""
    sleeps: list[float] = []

    def blocking_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        raise AssertionError("the job blocked the event loop waiting for its lease")

    waiting = _settings(tmp_path).model_copy(update={"lease_wait_seconds": 30.0})
    monkeypatch.setattr("gflow_cli.profile_lease.get_settings", lambda: waiting)
    # Only the lease module's clock: `Popen.wait` sleeps through the real `time` on POSIX.
    clock = SimpleNamespace(monotonic=time.monotonic, time=time.time, sleep=blocking_sleep)
    monkeypatch.setattr("gflow_cli.profile_lease.time", clock)
    db_path = _settings(tmp_path).resolved_db_path()
    with _held_by_another_process(tmp_path, db_path, "api-image"):
        provider, row = await _run_with(
            tmp_path, monkeypatch, [ImageResult(PNG, "image/png", "i-1", {})]
        )
    assert sleeps == []
    assert provider.calls == 0
    assert row is not None and row.status == "pending"


def test_startup_recovery_skips_a_row_whose_lease_cannot_be_taken(tmp_path: Path) -> None:
    """Any lease error leaves that row for the next start; recovery goes on."""
    from gflow_cli.worker.queue import recover_processing

    settings = _settings(tmp_path)
    _strand_gemini_row(settings, "unlockable")
    _strand_gemini_row(settings, "lockable")

    class Lease:
        def __init__(self, task_id: str) -> None:
            self.task_id = task_id

        def try_acquire(self) -> bool:
            if self.task_id == "unlockable":
                raise OSError("lock directory is not writable")
            return True

        def release_and_remove(self) -> None:
            pass

    with DataStore.open(settings.resolved_db_path()) as store:
        repo = QueueRepository(store)
        counts = recover_processing(repo, GEMINI_PROFILE, lease=Lease)  # type: ignore[arg-type]
        unlockable, lockable = repo.get_task("unlockable"), repo.get_task("lockable")
    assert counts == {"failed": 0, "indeterminate": 1}
    assert unlockable is not None and unlockable.status == "processing"
    assert lockable is not None and lockable.status == "indeterminate"


@pytest.mark.asyncio
async def test_finished_api_job_removes_its_lock_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.worker.task_lease import task_lease

    lock_path = task_lease(_settings(tmp_path).resolved_db_path(), "api-image").lock_path
    _provider, row = await _run_with(
        tmp_path, monkeypatch, [ImageResult(PNG, "image/png", "i-1", {})]
    )
    assert row is not None and row.status == "completed"
    assert not lock_path.exists()


@pytest.mark.asyncio
async def test_recovery_skips_a_task_leased_before_its_claim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lease is held before processing is visible, so recovery cannot settle a live job."""
    from gflow_cli.worker.queue import recover_processing

    def recover(worker: FlowWorker, _provider: _FakeProvider) -> None:
        assert recover_processing(worker.repo, GEMINI_PROFILE)["failed"] == 0

    provider, row = await _run_with(
        tmp_path, monkeypatch, [ImageResult(PNG, "image/png", "i-1", {})], before_run=recover
    )
    assert provider.calls == 1
    assert row is not None and row.status == "completed"


def test_one_unrecorded_image_is_listed_beside_the_catalogued_ones() -> None:
    """One of several catalog writes fails: every paid file is still reported."""
    asset = SimpleNamespace(flow_media_id="m1", local_files=[SimpleNamespace(path="a.png")])
    checkpoint = {
        "phase": "completed",
        "result_warnings": [{"type": "catalog_not_updated", "path": "b.png"}],
    }
    files, _fallback = codec.partition_output_files([asset], checkpoint)
    assert files == ["a.png", "b.png"]


@pytest.mark.parametrize("status", ["indeterminate", "abandoned"])
def test_task_status_message_of_a_gemini_job_names_the_api_key_not_flow(status: str) -> None:
    task = SimpleNamespace(
        task_type="t2i", status=status, profile_name=GEMINI_PROFILE, payload={}, error=None
    )
    message = tasks_extension._status_message(cast(QueueTask, task))
    assert message is not None
    assert "Google AI Studio" in message
    assert "Flow" not in message


def test_a_gemini_task_carries_no_flow_retirement_warning() -> None:
    """Flow retiring a model says nothing about the same model in the Gemini API."""
    payload = {"model": "GEM_PIX_2", "prompt": "p", "count": 1}
    flow = SimpleNamespace(task_type="t2i", profile_name="default", payload=payload)
    gemini = SimpleNamespace(task_type="t2i", profile_name=GEMINI_PROFILE, payload=payload)

    assert codec._retirement_warnings(cast(QueueTask, flow))  # the control: Flow still warns
    assert codec._retirement_warnings(cast(QueueTask, gemini)) == []


def test_cloud_storage_uris_appear_in_mcp_files() -> None:
    """#2074: cloud-only assets report their cloud_uri in MCP files and fallback_files."""
    delivered = SimpleNamespace(
        flow_media_id="m1", local_files=[SimpleNamespace(path=None, cloud_uri="gs://bucket/a.png")]
    )
    missing = SimpleNamespace(
        flow_media_id="m2", local_files=[SimpleNamespace(path=None, cloud_uri="gs://bucket/b.png")]
    )
    files, fallback = codec.partition_output_files(
        [delivered, missing],
        {"phase": "completed", "missing_media_ids": ["m2"]},
        requested=2,
    )
    assert files == ["gs://bucket/a.png"]
    assert fallback == ["gs://bucket/b.png"]

    _ok, unverified = codec.partition_output_files([delivered, missing], None, requested=2)
    assert unverified == ["gs://bucket/a.png", "gs://bucket/b.png"]


@pytest.mark.asyncio
async def test_partial_corrupt_image_delivers_good_file_and_reports_exit_80(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2074: a corrupt second image preserves its bytes and returns a partial exit-80 result."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buf, format="PNG")
    good = buf.getvalue()
    truncated = good[: len(good) // 2]

    provider, row = await _run_with(
        tmp_path,
        monkeypatch,
        [
            ImageResult(good, "image/png", "interaction-1", {}),
            ImageResult(truncated, "image/png", "interaction-2", {}),
        ],
        count=2,
    )
    assert provider.calls == 2
    assert row is not None and row.status == "failed"
    assert row.error is not None
    assert row.error["exit_code"] == 80
    assert row.error["partial"] is True
    assert row.error["requested"] == 2
    assert row.error["returned"] == 1
    assert (row.error["charged"], row.error["next_action"]) == ("yes", "reconcile")
    assert len(row.error["files"]) == 1
    assert Path(row.error["files"][0]).read_bytes() == good
    saved_files = list((tmp_path / "out").rglob("*.png"))
    assert len(saved_files) == 2
    assert any(p.read_bytes() == truncated for p in saved_files)
