"""One ``idempotency_key`` starts at most one generation (#2238, MCP half).

The real tool, queue and worker run; only the job body is replaced. The crash and race cases
use real processes, because the guarantee is about processes that die or run side by side.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from gflow_cli.config import Settings
from gflow_cli.data.store import DataStore
from gflow_cli.mcp import idempotency, image_tools, tasks_extension, tools
from gflow_cli.mcp.idempotency import task_id_for
from gflow_cli.worker.daemon import FlowWorker
from gflow_cli.worker.queue import QueueRepository, QueueTask

# Each test repeats a call on purpose; one call reads its row twice, however often it is repeated.
pytestmark = pytest.mark.sharpit(allow_n_plus_one=True)

KEY = "one-intended-take"


class _Jobs:
    """Counts the jobs that ran, and settles each row as the worker would."""

    def __init__(self) -> None:
        self.ran: list[str] = []
        self.fail = False
        self.gate: asyncio.Event | None = None
        self.started = asyncio.Event()

    async def __call__(self, worker: FlowWorker, task: QueueTask) -> None:
        self.ran.append(task.task_id)
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            error = {"title": "Refused", "detail": "x", "charged": "no", "next_action": "retry"}
            worker.repo.update_task_status(task.task_id, status="failed", error=error)
        else:
            worker.repo.update_task_status(task.task_id, status="completed", flow_media_id="m-1")


@pytest.fixture
def jobs(tmp_path: Path) -> Iterator[_Jobs]:
    settings = Settings(
        _env_file=None,  # pyright: ignore[reportCallIssue]
        home=tmp_path / "home",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "gflow.db",
    )
    ran = _Jobs()

    async def process(self: FlowWorker, task: QueueTask) -> None:
        await ran(self, task)

    with (
        patch("gflow_cli.mcp.tools._resolve_and_validate_profile", side_effect=lambda p: p),
        patch("gflow_cli.mcp.tools.get_settings", return_value=settings),
        patch("gflow_cli.worker.daemon.FlowWorker.process_task", process),
    ):
        yield ran
    tasks_extension.DETACHED.clear()


async def _image(**arguments: Any) -> dict[str, Any]:
    call = {"prompt": "a lighthouse", "idempotency_key": KEY} | arguments
    return await image_tools.gflow_generate_image(**call)


async def _settled() -> None:
    if running := list(tasks_extension.DETACHED.values()):
        await asyncio.wait(running, timeout=5)


async def test_a_repeated_call_returns_the_first_outcome_and_runs_nothing(jobs: _Jobs) -> None:
    first, second = await _image(), await _image()
    assert first["status"] == second["status"] == "completed"
    assert first["task_id"] == second["task_id"]
    assert "idempotent_replay" not in first
    assert second["idempotent_replay"] is True
    assert len(jobs.ran) == 1


async def test_without_a_key_each_call_is_a_new_generation(jobs: _Jobs) -> None:
    await _image(idempotency_key=None)
    await _image(idempotency_key=None)
    assert len(set(jobs.ran)) == 2


async def test_two_keys_are_two_takes_of_one_prompt(jobs: _Jobs) -> None:
    await _image()
    await _image(idempotency_key="another take")
    assert len(set(jobs.ran)) == 2


@pytest.mark.parametrize(
    "changed", [{"prompt": "a harbour"}, {"count": 2}, {"profile": "work"}, {"model": "nano3"}]
)
async def test_the_key_of_another_request_is_refused(jobs: _Jobs, changed: dict[str, Any]) -> None:
    await _image()
    reply = await _image(**changed)
    assert reply["error"]["title"] == "Idempotency Key Reused"
    assert (reply["error"]["charged"], reply["error"]["next_action"]) == ("no", "fix_input")
    assert len(jobs.ran) == 1


async def test_a_finished_outcome_does_not_wait_for_another_job(jobs: _Jobs) -> None:
    first = await _image()
    async with tools._profile_lock("default"):  # another job of the profile is running
        again = await asyncio.wait_for(_image(), timeout=5)
    assert again == first | {"idempotent_replay": True}


@pytest.mark.parametrize("failed", [False, True])
async def test_the_collection_is_part_of_the_request(jobs: _Jobs, failed: bool) -> None:
    """The images move after the job, so the same key must not move them somewhere else."""
    moves: list[str] = []

    async def move(*_: Any, collection: str, **__: Any) -> dict[str, Any]:
        moves.append(collection)
        if failed:
            raise RuntimeError("move failed")
        return {"moved_count": 1}

    project = "9f0c1d2e-3b4a-4c5d-8e7f-001122334455"
    with patch("gflow_cli.services.collections.move_to_collection_service", move):
        first = await _image(idempotency_key=KEY, project=project, collection="A")
        refused = await _image(idempotency_key=KEY, project=project, collection="B")
        repeated = await _image(idempotency_key=KEY, project=project, collection="A")
    assert refused["error"]["title"] == "Idempotency Key Reused"
    assert first["status"] == repeated["status"] == "completed"
    if failed:
        assert first["collection_move_error"] == "move failed"
    else:
        assert first["collection"]["moved_count"] == 1
    assert repeated["idempotent_replay"] is True
    assert "collection" not in repeated
    assert "unknown" in repeated["collection_move_error"]
    assert moves == ["A"]
    assert len(jobs.ran) == 1


async def test_a_reference_with_new_content_is_another_request(jobs: _Jobs, tmp_path: Path) -> None:
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"first")
    await _image(reference_images=[str(ref)])
    assert (await _image(reference_images=[str(ref)]))["idempotent_replay"] is True
    ref.write_bytes(b"second")
    reply = await _image(reference_images=[str(ref)])
    assert reply["error"]["title"] == "Idempotency Key Reused"
    assert len(jobs.ran) == 1


async def test_a_swap_during_key_lookup_leaves_no_row(jobs: _Jobs, tmp_path: Path) -> None:
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"first")

    async def swap(*args: Any, **kwargs: Any) -> None:
        ref.write_bytes(b"second")

    with patch.object(idempotency, "replay", swap):
        reply = await _image(reference_images=[str(ref)])
    assert reply["status"] == "error"
    assert reply["error"]["status"] == 400
    with DataStore.open(tmp_path / "gflow.db") as store:
        assert QueueRepository(store).get_task(task_id_for(KEY)) is None
    assert jobs.ran == []


async def test_a_keyed_job_also_checks_files_resolved_from_ids(jobs: _Jobs, tmp_path: Path) -> None:
    direct, resolved = tmp_path / "direct.png", tmp_path / "resolved.png"
    direct.write_bytes(b"input")
    resolved.write_bytes(b"catalog")
    with patch.object(tools, "_resolve_ref_local_path", return_value=(str(resolved), None)):
        reply = await tools._run_generation_task(
            profile="default",
            task_type="r2v",
            payload={"reference_images": [str(direct)], "refs": ["asset"]},
            wait=False,
            idempotency_key=KEY,
        )
    await tasks_extension.drain_detached()
    with DataStore.open(tmp_path / "gflow.db") as store:
        row = QueueRepository(store).get_task(reply["task_id"])
        assert row is not None
        assert row.payload["input_sha256"] == tools.input_digests(
            {"reference_images": [str(direct), str(resolved)]}
        )


@pytest.mark.parametrize("submitted", [False, True])
async def test_shutdown_leaves_another_servers_claim_alone(
    jobs: _Jobs, tmp_path: Path, submitted: bool
) -> None:
    reply = await _image(wait=False)
    task_id = reply["task_id"]
    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = QueueRepository(store)
        with repo.hold_task(task_id, "other-server") as claimed:
            assert claimed is not None
            if submitted:
                repo.write_checkpoint(
                    task_id, {"phase": "submit_attempted", "may_have_spent": True}
                )
            await tasks_extension.drain_detached()
            row = repo.get_task(task_id)
            assert row is not None and row.status == "processing"
            assert row.error is None


async def test_where_the_window_shows_is_not_part_of_the_request(jobs: _Jobs) -> None:
    await _image()
    assert (await _image(browser_visibility="headless"))["idempotent_replay"] is True
    assert len(jobs.ran) == 1


async def test_a_recorded_failure_is_returned_not_retried(jobs: _Jobs) -> None:
    jobs.fail = True
    await _image()
    reply = await _image()
    assert (reply["status"], reply["idempotent_replay"]) == ("failed", True)
    assert reply["error"]["title"] == "Refused"
    assert len(jobs.ran) == 1


@pytest.mark.parametrize("key", ["", "   ", "x" * 256])
async def test_an_unusable_key_is_refused_before_anything_is_queued(jobs: _Jobs, key: str) -> None:
    reply = await _image(idempotency_key=key)
    assert reply["error"]["title"] == "Invalid idempotency_key"
    assert jobs.ran == []


async def test_concurrent_calls_share_one_job(jobs: _Jobs) -> None:
    replies = await asyncio.gather(*(_image() for _ in range(5)))
    assert [r["status"] for r in replies] == ["completed"] * 5
    assert len(jobs.ran) == 1


async def test_a_background_job_is_reported_while_it_runs_and_after(jobs: _Jobs) -> None:
    jobs.gate = asyncio.Event()
    first = await _image(wait=False)
    await asyncio.wait_for(jobs.started.wait(), timeout=5)
    again = await _image(wait=False)
    assert (again["status"], again["task_id"]) == ("pending", first["task_id"])
    real, queued_up = tools._execute_claimed, asyncio.Event()

    async def execute(*args: Any) -> None:
        queued_up.set()
        await real(*args)

    with patch("gflow_cli.mcp.tools._execute_claimed", execute):
        waiting = asyncio.create_task(_image(wait=True))
        await asyncio.wait_for(queued_up.wait(), timeout=5)
        assert not waiting.done()
        jobs.gate.set()
        assert (await waiting)["status"] == "completed"
    await _settled()
    assert (await _image(wait=False))["status"] == "completed"
    assert len(jobs.ran) == 1


async def test_a_call_that_loses_the_insert_race_replays(jobs: _Jobs) -> None:
    """Both calls find no row; the primary key decides, and the loser reads the winner's."""
    real, looked = idempotency.replay, []

    async def blind_once(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        looked.append(1)
        return None if len(looked) == 1 else await real(*args, **kwargs)

    for wait in (True, False):
        looked.clear()
        key = f"race-{wait}"
        await _image(idempotency_key=key)
        looked.clear()
        with patch("gflow_cli.mcp.idempotency.replay", blind_once):
            reply = await _image(idempotency_key=key, wait=wait)
        assert (reply["status"], reply["idempotent_replay"]) == ("completed", True)
    assert len(jobs.ran) == 2  # one per key


@pytest.mark.parametrize("wait", [True, False])
async def test_a_row_never_claimed_runs_once_on_the_next_call(jobs: _Jobs, wait: bool) -> None:
    """The first process died between the insert and the claim: nothing was submitted."""

    async def dies(*_: Any) -> None:
        raise asyncio.CancelledError

    with patch("gflow_cli.mcp.tools._execute_claimed", dies), pytest.raises(asyncio.CancelledError):
        await _image()
    assert jobs.ran == []
    await _image(wait=wait)
    await _settled()
    assert (await _image())["status"] == "completed"
    assert len(jobs.ran) == 1


async def test_an_orphan_stopped_before_its_claim_runs_only_on_a_repeat(
    jobs: _Jobs, tmp_path: Path
) -> None:
    """docs/MCP.md, 6.4: polling reads ``working``; only the repeated call starts the job."""

    async def dies(*_: Any) -> None:
        raise asyncio.CancelledError

    with patch("gflow_cli.mcp.tools._execute_claimed", dies), pytest.raises(asyncio.CancelledError):
        await _image()
    await _image(wait=False)
    await tasks_extension.drain_detached()  # this server stops too
    with DataStore.open(tmp_path / "gflow.db") as store:
        row = QueueRepository(store).get_task(task_id_for(KEY))
    assert row is not None and row.status == "pending"
    assert tasks_extension._mcp_status(row) == "working"
    assert jobs.ran == []
    assert (await _image())["status"] == "completed"
    assert len(jobs.ran) == 1


async def test_an_orphan_that_cannot_run_leaves_its_row_alone(jobs: _Jobs, tmp_path: Path) -> None:
    async def breaks(*_: Any) -> None:
        raise RuntimeError("no lock")

    with patch("gflow_cli.mcp.tools._execute_claimed", breaks):
        await _image()
        reply = await _image(wait=False)
        await _settled()
    assert reply["status"] == "pending"
    with DataStore.open(tmp_path / "gflow.db") as store:
        row = QueueRepository(store).get_task(task_id_for(KEY))
    assert row is not None and row.status == "pending"


async def test_every_keyed_tool_passes_its_key_on(tmp_path: Path) -> None:
    """The four tools that take the parameter hand it to the queue."""
    from gflow_cli.mcp import video_edit_tools, video_extend_tools

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"clip")
    seen: list[str | None] = []

    async def record(**kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs["idempotency_key"])
        return {"status": "pending"}

    with (
        patch("gflow_cli.mcp.tools._resolve_and_validate_profile", return_value="default"),
        patch("gflow_cli.mcp.tools._run_generation_task", record),
    ):
        await image_tools.gflow_generate_image(prompt="x", idempotency_key="a")
        await image_tools.gflow_generate_image(prompt="x", provider="gemini", idempotency_key="b")
        await tools.gflow_generate_video(prompt="x", idempotency_key="c")
        project = "123e4567-e89b-12d3-a456-426614174000"
        extended = await video_extend_tools.gflow_extend_video(
            source=str(clip), prompt="x", project=project, idempotency_key="d"
        )
        edited = await video_edit_tools.gflow_edit_video(
            source=str(clip), prompt="x", project=project, idempotency_key="e"
        )
    assert seen == ["a", "b", "c", "d", "e"], (extended, edited)


async def test_the_first_caller_is_not_told_failed_when_a_repeat_took_its_job(
    jobs: _Jobs, tmp_path: Path
) -> None:
    """Another process repeats the call after this one queued the row and before it claimed it."""

    async def claimed_elsewhere(_profile: str, task_id: str, db_path: Path) -> None:
        with DataStore.open(db_path) as store:
            store.conn.execute(
                "UPDATE generation_queue SET status = 'processing' WHERE task_id = ?", (task_id,)
            )
            store.conn.commit()

    with patch.object(tools, "_execute_claimed", claimed_elsewhere):
        reply = await _image()
    assert (reply["status"], reply["task_id"]) == ("pending", task_id_for(KEY))
    assert "error" not in reply
    assert jobs.ran == []


# --- real processes ---------------------------------------------------------------------------

_CHILD = """\
import asyncio, json, os, sys
from pathlib import Path
from unittest.mock import patch
from gflow_cli.config import Settings
from gflow_cli.mcp import image_tools
from gflow_cli.worker.daemon import FlowWorker
from gflow_cli.worker.queue import make_checkpoint_document

root, die = Path(sys.argv[1]), sys.argv[2]
settings = Settings(
    _env_file=None, home=root / "home", output_dir=root / "out", db_path=root / "gflow.db"
)

async def process(self, task):
    with open(root / "submits", "a") as log:
        log.write("submit\\n")
    if die == "after-submit":
        self.repo.write_checkpoint(
            task.task_id,
            make_checkpoint_document(
                claimant="x", phase="submit_attempted", may_have_spent=True, project_id=None
            ),
        )
        os._exit(9)
    await asyncio.sleep(0.3)
    self.repo.update_task_status(task.task_id, status="completed", flow_media_id="m-1")

async def dies(*_):
    os._exit(9)

async def main():
    patches = [
        patch("gflow_cli.mcp.tools._resolve_and_validate_profile", return_value="default"),
        patch("gflow_cli.mcp.tools.get_settings", return_value=settings),
        patch.object(FlowWorker, "process_task", process),
    ]
    if die == "before-claim":
        patches.append(patch("gflow_cli.mcp.tools._execute_claimed", dies))
    for p in patches:
        p.start()
    reply = await image_tools.gflow_generate_image(prompt="a lighthouse", idempotency_key="k")
    print("REPLY" + json.dumps(reply))

asyncio.run(main())
"""


def _start(root: Path, die: str = "") -> subprocess.Popen[str]:
    script = root / "child.py"
    script.write_text(_CHILD, encoding="utf-8")
    return subprocess.Popen(
        [sys.executable, str(script), str(root), die],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )


def _reply(child: subprocess.Popen[str]) -> dict[str, Any]:
    out, err = child.communicate(timeout=60)
    assert child.returncode == 0, err
    return json.loads(out.rpartition("REPLY")[2])


def _submits(root: Path) -> int:
    log = root / "submits"
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_processes_racing_with_one_key_submit_once(tmp_path: Path) -> None:
    DataStore.open(tmp_path / "gflow.db").close()  # migrations are not what is raced here
    replies = [_reply(child) for child in [_start(tmp_path) for _ in range(3)]]
    assert _submits(tmp_path) == 1
    assert {r["status"] for r in replies} <= {"completed", "pending"}
    assert len({r["task_id"] for r in replies}) == 1
    assert _reply(_start(tmp_path))["status"] == "completed"
    assert _submits(tmp_path) == 1


def test_a_process_killed_after_its_submit_is_never_submitted_again(tmp_path: Path) -> None:
    killed = _start(tmp_path, "after-submit")
    assert killed.wait(timeout=60) == 9
    reply = _reply(_start(tmp_path))
    assert (reply["status"], reply["idempotent_replay"]) == ("failed", True)
    assert (reply["error"]["charged"], reply["error"]["next_action"]) == ("maybe", "reconcile")
    assert _submits(tmp_path) == 1


def test_a_process_killed_before_its_claim_is_run_by_the_next_call(tmp_path: Path) -> None:
    killed = _start(tmp_path, "before-claim")
    assert killed.wait(timeout=60) == 9
    assert _submits(tmp_path) == 0
    assert _reply(_start(tmp_path))["status"] == "completed"
    assert _submits(tmp_path) == 1
