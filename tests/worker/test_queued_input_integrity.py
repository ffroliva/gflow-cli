"""A local file replaced while its job waits in the queue is refused, not uploaded.

The MCP tools check an input path when the tool is called. The worker opens the file later,
so whoever can write in that directory could swap it in between. The digest taken when the
job is queued is what the worker holds the file to, before any client exists.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.worker.daemon import FlowWorker
from gflow_cli.worker.input_integrity import input_digests
from gflow_cli.worker.queue import QueueRepository, QueueTask

FRAME = "start_image"


@pytest.fixture
def db(tmp_path: Path) -> Iterator[DataStore]:
    store = DataStore.open(tmp_path / "gflow.db")
    DataRepository(store).upsert_profile("default", tmp_path / "profile_default")
    DataRepository(store).upsert_profile("gemini.api", tmp_path / "profile_gemini.api")
    try:
        yield store
    finally:
        store.close()


def _payload(path: Path, key: str) -> tuple[str, dict[str, Any]]:
    """A valid payload that names ``path`` under ``key``, and its task type."""
    value = str(path)
    return {
        "start_image": ("i2v", {"mode": "i2v", "start_image": value}),
        "end_image": ("i2v", {"mode": "i2v", "start_image": value, "end_image": value}),
        "reference_images": ("r2v", {"mode": "r2v", "reference_images": [value]}),
        "ref_paths": ("i2i", {"refs": [], "ref_paths": [value]}),
        "source_video": ("edit", {"source_video": value}),
        "manifest_path": (
            "movie",
            {
                "manifest_path": value,
                "out_dir": str(path.parent),
                "max_credits": 1,
                "fail_fast": True,
                "run_id": None,
            },
        ),
        "prompt_files": ("t2v", {"prompt_files": {"look at frame.png": value}}),
    }[key]


async def _run(db: DataStore, task_type: str, payload: dict[str, Any], profile: str) -> QueueTask:
    repo = QueueRepository(db)
    repo.enqueue_task("job", profile, task_type, payload)
    worker = FlowWorker(profile, str(db.path))
    try:
        with worker.repo.hold_task("job", "test") as claimed:
            assert claimed is not None
            await worker.run_task(claimed)
    finally:
        worker.close()
    row = repo.get_task("job")
    assert row is not None
    return row


def _replace(path: Path) -> None:
    other = path.with_name("other")
    other.write_bytes(b"a private file")
    os.replace(other, path)


def _delete(path: Path) -> None:
    path.unlink()


def _become_a_directory(path: Path) -> None:
    path.unlink()
    path.mkdir()


KEYS = [
    "start_image",
    "end_image",
    "reference_images",
    "ref_paths",
    "source_video",
    "manifest_path",
    "prompt_files",
]


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("tamper", [_replace, _delete, _become_a_directory])
async def test_a_file_changed_after_queueing_is_refused_before_any_client(
    db: DataStore, tmp_path: Path, key: str, tamper: Any
) -> None:
    path = tmp_path / "frame.png"
    path.write_bytes(b"the approved file")
    task_type, fields = _payload(path, key)
    payload = {"prompt": "a tram", **fields}
    payload["input_sha256"] = input_digests(payload)
    tamper(path)

    no_client = MagicMock(side_effect=AssertionError("a client was opened"))
    with patch("gflow_cli.worker.daemon.FlowApiClient", no_client):
        row = await _run(db, task_type, payload, "default")

    assert row.status == "failed"
    error = row.error or {}
    assert error["type"].endswith("/configuration")
    assert (error["charged"], error["next_action"]) == ("no", "fix_input")
    assert "frame.png" in error["detail"]
    assert "a private file" not in str(error)
    no_client.assert_not_called()


async def test_the_gemini_job_checks_its_files_before_the_billed_call(
    db: DataStore, tmp_path: Path
) -> None:
    path = tmp_path / "frame.png"
    path.write_bytes(b"the approved file")
    payload: dict[str, Any] = {
        "prompt": "a tram",
        "provider": "gemini",
        "refs": [],
        "ref_paths": [str(path)],
        "references": [str(path)],
        "count": 1,
    }
    payload["input_sha256"] = input_digests(payload)
    _replace(path)
    billed = AsyncMock(side_effect=AssertionError("the provider was called"))
    with patch("gflow_cli.worker.api_image_task.generate_api_images", billed):
        row = await _run(db, "i2i", payload, "gemini.api")
    assert row.status == "failed"
    assert (row.error or {})["charged"] == "no"
    billed.assert_not_called()


@pytest.mark.parametrize("digests", ["unchanged", "absent"])
async def test_an_unchanged_file_and_a_row_from_an_older_version_still_run(
    db: DataStore, tmp_path: Path, digests: str
) -> None:
    path = tmp_path / "frame.png"
    path.write_bytes(b"the approved file")
    payload: dict[str, Any] = {"prompt": "a tram", "mode": "i2v", "start_image": str(path)}
    if digests == "unchanged":
        payload["input_sha256"] = input_digests(payload)
    reached = MagicMock(side_effect=RuntimeError("client reached"))
    with patch("gflow_cli.worker.daemon.FlowApiClient", reached):
        await _run(db, "i2v", payload, "default")
    reached.assert_called_once()


def test_every_local_path_of_a_payload_is_digested(tmp_path: Path) -> None:
    for key in KEYS:
        path = tmp_path / f"{key}.bin"
        path.write_bytes(key.encode())
        assert str(path) in input_digests(_payload(path, key)[1]), key
    assert input_digests({"prompt": "no files", "start_image": None}) == {}


def test_a_symlink_repointed_after_queueing_does_not_match(tmp_path: Path) -> None:
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.worker.input_integrity import refuse_changed_inputs

    approved, private = tmp_path / "a.png", tmp_path / "private.png"
    approved.write_bytes(b"approved")
    private.write_bytes(b"private")
    link = tmp_path / "frame.png"
    try:
        link.symlink_to(approved)
    except OSError:
        pytest.skip("this account cannot create symlinks")
    payload: dict[str, Any] = {FRAME: str(link)}
    payload["input_sha256"] = input_digests(payload)
    refuse_changed_inputs(payload)
    link.unlink()
    link.symlink_to(private)
    with pytest.raises(ConfigurationError):
        refuse_changed_inputs(payload)


async def test_the_tool_queues_the_digest_of_the_file_it_checked(
    db: DataStore, tmp_path: Path
) -> None:
    """The writer side, through the MCP enqueue: both ``wait`` values share it."""
    from gflow_cli.mcp import tools

    path = tmp_path / "frame.png"
    path.write_bytes(b"the approved file")
    settings = MagicMock(
        resolved_db_path=lambda: db.path, profile_subdir=lambda _: tmp_path / "profile_default"
    )
    with (
        patch("gflow_cli.mcp.tools.get_settings", return_value=settings),
        patch("gflow_cli.mcp.tools._execute_claimed", AsyncMock()),
    ):
        for wait in (True, False):
            payload = {"prompt": "a tram", "mode": "i2v", "start_image": str(path)}
            reply = await tools._run_generation_task(  # pyright: ignore[reportPrivateUsage]
                profile="default", task_type="i2v", payload=payload, wait=wait
            )
            await asyncio.sleep(0)
            row = QueueRepository(db).get_task(reply["task_id"])
            assert row is not None
            assert row.payload["input_sha256"] == input_digests({FRAME: str(path)})
