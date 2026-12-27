"""Live E2E for ``gflow reconcile`` and ``gflow_reconcile_task`` (#1199).

Takes the newest finished clip and the newest image of the e2e profile from its local catalog,
seeds an ISOLATED queue with jobs that name them as if their worker had stopped after the
submit, and settles those jobs from Flow's own project listing (``Zzl0ze``):

1. ``indeterminate`` jobs of the clip and of the image become ``completed``.
2. An ``abandoned`` job of the clip, settled over MCP, keeps its state and gains the outcome.
3. The control: a job naming a media id Flow never issued, in the same project, stays unknown.

**Costs ZERO credits**: one browser-free read per job, nothing generated or downloaded.

    GFLOW_CLI_E2E_PROFILE=<profile-name> uv run pytest -m e2e_auth -v \\
        tests/e2e/test_reconcile_e2e.py
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.queries import list_images, list_videos
from gflow_cli.data.store import DataStore
from gflow_cli.errors import EXIT_CODE_MAP, MediaAttributionError
from gflow_cli.mcp.reconcile_tools import gflow_reconcile_task
from gflow_cli.worker.queue import QueueRepository, abort_task, mark_interrupted
from tests.worker.queue_helpers import claim_and_release_task

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth, pytest.mark.e2e_data]

# Read at import: the autouse `_isolate_settings` points every test at an empty catalog.
_REAL_DB_PATH = os.environ.get("GFLOW_CLI_DB_PATH")


def _newest(profile: str) -> tuple[tuple[str, str], tuple[str, str]]:
    """(media id, project id) of the newest finished clip and of the newest image."""
    db = get_settings().resolved_db_path()
    clip = next(
        (
            (row.media_id, row.project_id)
            for row in list_videos(db_path=db, profile=profile, limit=1000, offset=0)
            if row.project_id and (row.status or "").endswith("_SUCCESSFUL")
        ),
        None,
    )
    image = next(
        (
            (row.media_id, row.project_id)
            for row in list_images(db_path=db, profile=profile, limit=1000, offset=0)
            if row.project_id
        ),
        None,
    )
    if clip is None or image is None:
        pytest.skip("the local catalog of the e2e profile needs one finished clip and one image")
    return clip, image


def _seed(db: Path, profile: str, task_id: str, task_type: str, media: tuple[str, str]) -> None:
    media_id, project_id = media
    with DataStore.open(db) as store:
        store.conn.execute(
            "INSERT OR IGNORE INTO profiles (name, first_seen_at) VALUES (?, CURRENT_TIMESTAMP)",
            (profile,),
        )
        store.conn.commit()
        repo = QueueRepository(store)
        repo.enqueue_task(task_id, profile, task_type, {"prompt": "p", "count": 1})
        claim_and_release_task(repo, task_id, "worker")
        repo.update_checkpoint(
            task_id,
            claimant="worker",
            phase="remote_started",
            may_have_spent=True,
            project_id=project_id,
            media_ids=(media_id,),
        )
        if task_id == "cancelled-clip":
            abort_task(repo, task_id)
        else:
            mark_interrupted(repo, task_id, repo.read_checkpoint(task_id), "worker crash")


def _status(db: Path, task_id: str) -> str:
    with DataStore.open(db) as store:
        task = QueueRepository(store).get_task(task_id)
    assert task is not None
    return task.status


def _reconcile(task_id: str) -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(main, ["reconcile", task_id, "--json"])
    return result.exit_code, json.loads(result.stdout)


def test_e2e_reconcile_settles_what_flow_lists_and_nothing_else(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = e2e_profile_dir.name.removeprefix("profile_")
    if _REAL_DB_PATH is None:
        monkeypatch.delenv("GFLOW_CLI_DB_PATH")
    else:
        monkeypatch.setenv("GFLOW_CLI_DB_PATH", _REAL_DB_PATH)
    reset_settings()
    clip, image = _newest(profile)

    db = tmp_path / "queue.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    reset_settings()
    _seed(db, profile, "clip", "t2v", clip)
    _seed(db, profile, "image", "t2i", image)
    _seed(db, profile, "cancelled-clip", "t2v", clip)
    _seed(db, profile, "never-issued", "t2v", (str(uuid.uuid4()), clip[1]))

    for task_id, charged in (("clip", "yes"), ("image", "no")):
        code, doc = _reconcile(task_id)
        assert (code, doc["outcome"]) == (0, "completed"), doc["reason"]
        assert (doc["changed"], doc["charged"]) == (True, charged)
        assert _status(db, task_id) == "completed"

    reply = asyncio.run(gflow_reconcile_task(task_id="cancelled-clip"))
    assert (reply["status"], reply["outcome"]) == ("ok", "completed"), reply
    assert reply["state"] == _status(db, "cancelled-clip") == "abandoned"

    code, doc = _reconcile("never-issued")
    assert (code, doc["outcome"]) == (EXIT_CODE_MAP[MediaAttributionError], "unknown")
    assert (doc["changed"], doc["charged"]) == (False, "maybe")
    assert _status(db, "never-issued") == "indeterminate"
