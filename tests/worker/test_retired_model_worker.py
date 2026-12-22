"""#2068 over the MCP queued path: the worker's real ``FlowApiClient`` refuses a retired model.

Only the browser is faked (``__aenter__`` installs a recording transport); the refusal comes
from the client's own retirement check, read from the profile's fresh catalog snapshot.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Self
from unittest.mock import MagicMock, patch

import pytest

from gflow_cli.api import _flow_generation
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.model_catalog import ModelFamily
from gflow_cli.config import get_settings
from gflow_cli.data.store import DataStore
from gflow_cli.services import model_catalog as svc
from gflow_cli.worker.daemon import FlowWorker
from gflow_cli.worker.queue import QueueRepository
from tests.worker.queue_helpers import claim_and_release_task

_SUBMITS: list[str] = []


class _Transport:
    def uses_page_owned_image_recaptcha(self) -> bool:
        return True

    async def generate_video(self, **_: Any) -> Any:
        _SUBMITS.append("video")
        return MagicMock()

    async def generate_images(self, **_: Any) -> list[Any]:
        _SUBMITS.append("image")
        return [MagicMock(media_name="m1", workflow_id="w1", transport=None)]


class _OfflineClient(FlowApiClient):
    async def __aenter__(self) -> Self:
        self.transport = _Transport()  # type: ignore[assignment]
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def create_project(self, *_: Any, **__: Any) -> Any:
        _SUBMITS.append("project")  # free, but recorded: the image path creates one first
        return ProjectInfo("p1", "T")


@pytest.mark.parametrize(
    ("task_type", "payload"),
    [
        ("t2v", {"prompt": "a crane", "aspect": "16:9", "model": "veo-quality"}),
        ("t2i", {"prompt": "a crane", "aspect": "1:1", "count": 1, "model": "nano-pro"}),
    ],
)
async def test_a_queued_job_on_a_retired_model_fails_uncharged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, task_type: str, payload: dict[str, Any]
) -> None:
    monkeypatch.setattr(_flow_generation, "_today", lambda: date(2026, 12, 23))
    pdir = get_settings().profile_subdir("default")
    pdir.mkdir(parents=True, exist_ok=True)
    listed = [ModelFamily(key, key, True, None) for key in ("veo_3_1_lite", "beluga_display")]
    assert svc.record_families(pdir, listed, observed_at=datetime.now(UTC))

    store = DataStore.open(tmp_path / "q.db")
    store.conn.execute(
        "INSERT INTO profiles(name, first_seen_at) VALUES ('default', '2026-12-22T00:00:00Z')"
    )
    repo = QueueRepository(store)
    repo.enqueue_task("t1", "default", task_type, payload)
    task = claim_and_release_task(repo, "t1", "worker")
    assert task is not None
    _SUBMITS.clear()
    worker = FlowWorker("default", str(store.path))
    with patch("gflow_cli.worker.daemon.FlowApiClient", _OfflineClient):
        await worker.process_task(task)
    worker.close()

    row = repo.get_task("t1")
    assert row is not None and row.status == "failed" and row.error is not None
    assert (row.error["exit_code"], row.error["charged"]) == (11, "no")
    assert "no longer lists" in row.error["detail"]
    assert "video" not in _SUBMITS and "image" not in _SUBMITS
    store.close()
