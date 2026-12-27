"""#1375 scenarios 5 and 6 over MCP: a video job on a model Flow is retiring carries a
``warnings`` entry on the ``wait=true`` reply and on the queued ``tasks/get`` result, and the
tool descriptions an agent reads name the fields."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mcp.types import GetTaskRequestParams

from gflow_cli.data.store import DataStore
from gflow_cli.mcp.tasks_extension import TasksExtension
from gflow_cli.mcp.tools import server, task_payload
from gflow_cli.worker.queue import QueueRepository

_RETIRING = {"type": "model_retiring", "model": "veo_3_1_fast", "retires_on": "2026-12-07"}


def _store(tmp_path: Path, model: object, status: str = "completed") -> DataStore:
    store = DataStore.open(tmp_path / "q.db")
    store.conn.execute(
        "INSERT OR IGNORE INTO profiles (name, first_seen_at) VALUES ('p', CURRENT_TIMESTAMP)"
    )
    repo = QueueRepository(store)
    payload: dict[str, Any] = {"prompt": "a lighthouse", "mode": "t2v"}
    if model is not None:
        payload["model"] = model
    repo.enqueue_task(task_id="t1", profile_name="p", task_type="t2v", payload=payload)
    repo.update_task_status("t1", status, error={"detail": "boom"} if status == "failed" else None)
    return store


def test_wait_true_reply_warns_about_a_retiring_model(tmp_path: Path) -> None:
    store = _store(tmp_path, "veo-fast")
    assert task_payload("p", "t1", store.path)["warnings"] == [_RETIRING]


def test_a_failed_job_on_a_retiring_model_still_warns(tmp_path: Path) -> None:
    store = _store(tmp_path, "veo-fast", status="failed")
    reply = task_payload("p", "t1", store.path)
    assert reply["status"] == "failed"
    assert reply["warnings"] == [_RETIRING]


@pytest.mark.parametrize("model", ["veo-lite", None, "a-model-gflow-no-longer-knows", 5])
def test_no_warnings_key_when_the_model_stays(tmp_path: Path, model: object) -> None:
    store = _store(tmp_path, model)
    assert "warnings" not in task_payload("p", "t1", store.path)


@pytest.mark.asyncio
async def test_queued_tasks_get_result_carries_the_warning(tmp_path: Path) -> None:
    store = _store(tmp_path, "veo-fast")
    ext = TasksExtension(data_store=store)
    reply = await ext._handle_get_task(None, GetTaskRequestParams(task_id="t1"))  # pyright: ignore[reportPrivateUsage]
    assert reply["result"]["structuredContent"]["warnings"] == [_RETIRING]


def test_tool_descriptions_name_the_retirement_fields() -> None:
    tools = server._tool_manager._tools  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    assert "retires_on" in (tools["gflow_list_models"].description or "")
    assert "model_retiring" in (tools["gflow_generate_video"].description or "")


@pytest.mark.asyncio
@pytest.mark.usefixtures("no_retired_models")
async def test_gflow_list_models_reads_live_catalog_and_records_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from datetime import UTC, datetime

    from gflow_cli.api import flow_wire
    from gflow_cli.config import get_settings, reset_settings
    from gflow_cli.mcp.tools import gflow_list_models
    from gflow_cli.services import model_catalog as svc

    fixture = Path(__file__).parent.parent / "fixtures" / "flow_htrjv_model_families.json"
    families = json.loads(fixture.read_text(encoding="utf-8"))["families"]
    for entry in families:
        if entry[3] == "veo_3_1_fast":
            entry[6] = [2026, 12, 22]

    pdir = get_settings().profile_subdir("denon")
    pdir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    reset_settings()

    async def fake_read(_profile_dir: Path, *, settings: Any = None) -> object:
        del settings
        return [families]

    observed = datetime(2026, 12, 3, 21, 45, 0, tzinfo=UTC)
    monkeypatch.setattr(flow_wire, "read_model_catalog", fake_read)
    monkeypatch.setattr(svc, "_utc_now", lambda: observed)

    result = await gflow_list_models(profile="denon", refresh=True)
    assert result["provenance"] == {"source": "live", "observed_at": "2026-12-03T21:45:00Z"}
    by_vid = {m["name"]: m for m in result["video"]["models"]}
    assert by_vid["veo_3_1_fast"]["retires_on"] == "2026-12-22"
    assert by_vid["veo_3_1_fast"]["retires_on_source"] == "live"


def test_task_payload_uses_local_snapshot_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, date, datetime

    from gflow_cli.api import flow_wire
    from gflow_cli.api.model_catalog import CatalogSnapshot, FamilySnapshot
    from gflow_cli.config import get_settings
    from gflow_cli.services import model_catalog as svc

    pdir = get_settings().profile_subdir("p")
    pdir.mkdir(parents=True, exist_ok=True)
    observed = datetime.now(UTC).replace(microsecond=0)
    snap = CatalogSnapshot(
        observed_at=observed,
        families=(
            FamilySnapshot("veo_3_1_fast", date(2026, 12, 20)),
            FamilySnapshot("veo_3_1_quality", None),
        ),
    )
    svc.save_snapshot(pdir, snap)

    async def boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("task_payload must never touch the network")

    monkeypatch.setattr(flow_wire, "read_model_catalog", boom)

    moved_store = _store(tmp_path / "m", "veo-fast")
    assert task_payload("p", "t1", moved_store.path)["warnings"] == [
        {"type": "model_retiring", "model": "veo_3_1_fast", "retires_on": "2026-12-20"}
    ]

    withdrawn_store = _store(tmp_path / "w", "veo-quality")
    assert "warnings" not in task_payload("p", "t1", withdrawn_store.path)


_IMAGE_RETIRING = {"type": "model_retiring", "model": "GEM_PIX_2", "retires_on": "2026-12-22"}


def _image_store(tmp_path: Path, payload: dict[str, Any]) -> DataStore:
    store = DataStore.open(tmp_path / "q.db")
    store.conn.execute(
        "INSERT OR IGNORE INTO profiles (name, first_seen_at) VALUES ('p', CURRENT_TIMESTAMP)"
    )
    repo = QueueRepository(store)
    repo.enqueue_task(task_id="i1", profile_name="p", task_type="t2i", payload=payload)
    repo.update_task_status("i1", "completed", error=None)
    return store


def test_an_image_job_on_a_retiring_model_warns(tmp_path: Path) -> None:
    store = _image_store(tmp_path, {"prompt": "x", "model": "nano-pro"})
    assert task_payload("p", "i1", store.path)["warnings"] == [_IMAGE_RETIRING]


@pytest.mark.parametrize(
    "payload",
    [
        {"prompt": "x", "model": "nano2"},
        {"prompt": "x", "model": "a-model-gflow-no-longer-knows"},
        {"prompt": "x"},
        # Flow's date is Flow's: another provider serves the model on its own schedule.
        {"prompt": "x", "model": "nano-pro", "provider": "another"},
    ],
    ids=["staying", "unknown", "default", "other-provider"],
)
def test_no_image_warning_when_flow_is_not_retiring_the_model(
    tmp_path: Path, payload: dict[str, Any]
) -> None:
    store = _image_store(tmp_path, payload)
    assert "warnings" not in task_payload("p", "i1", store.path)


def test_the_image_tool_description_names_the_warning() -> None:
    tools = server._tool_manager._tools  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    assert "model_retiring" in (tools["gflow_generate_image"].description or "")


_MOVIE_MIXED_TOML = """
title = "Retirement test"
project = "proj-1"

[[characters]]
name = "Ada"
identity = "entity"
face_prompt = "portrait of Ada"
model = "nanopro"

[[characters]]
name = "Ben"
identity = "entity"
face_prompt = "portrait of Ben"
model = "nanopro"

[[characters]]
name = "Cal"
identity = "entity"
face_prompt = "portrait of Cal"
model = "nano2"

[[scenes]]
id = "s1"
action = "Ada walks"
model = "veo-fast"

[[scenes]]
id = "s2"
action = "Ben runs"
model = "veo_3_1_fast"

[[scenes]]
id = "s3"
action = "Cal waves"
model = "veo-lite"

[[scenes]]
id = "s4"
action = "An empty street"
"""

_MOVIE_STAYING_TOML = """
title = "Staying models"
project = "proj-1"

[[characters]]
name = "Dot"
identity = "text"
appearance = "red coat"
model = "nanopro"

[[characters]]
name = "Cal"
identity = "entity"
face_prompt = "portrait of Cal"
model = "nano2"

[[scenes]]
id = "s1"
action = "Cal waves"
model = "veo-lite"

[[scenes]]
id = "s2"
action = "An empty street"
"""


def _movie_store(
    tmp_path: Path,
    manifest_toml: str | None,
    *,
    status: str = "completed",
) -> DataStore:
    from gflow_cli.movie_manifest import MovieState
    from gflow_cli.services.movie_run import result_path_for

    manifest = tmp_path / "movie.toml"
    if manifest_toml is not None:
        manifest.write_text(manifest_toml, encoding="utf-8")
    if status == "completed":
        state_path = MovieState.state_path_for(manifest)
        result_path_for(state_path, "m1").write_text(
            '{"status": "ok", "scenes": [], "completed_media_ids": []}',
            encoding="utf-8",
        )
    store = DataStore.open(tmp_path / "q.db")
    store.conn.execute(
        "INSERT OR IGNORE INTO profiles (name, first_seen_at) VALUES ('p', CURRENT_TIMESTAMP)"
    )
    repo = QueueRepository(store)
    repo.enqueue_task(
        task_id="m1",
        profile_name="p",
        task_type="movie",
        payload={
            "manifest_path": str(manifest),
            "out_dir": str(tmp_path),
            "max_credits": 100,
            "fail_fast": False,
            "run_id": "r1",
        },
    )
    repo.update_task_status(
        "m1", status, error={"detail": "boom"} if status != "completed" else None
    )
    return store


def test_a_completed_movie_task_warns_once_per_distinct_retiring_model(tmp_path: Path) -> None:
    store = _movie_store(tmp_path, _MOVIE_MIXED_TOML, status="completed")
    reply = task_payload("p", "m1", store.path)
    assert reply["status"] == "completed"
    assert reply["warnings"] == [_IMAGE_RETIRING, _RETIRING]


@pytest.mark.parametrize("status", ["failed", "indeterminate"])
def test_a_not_completed_movie_task_carries_scenes_and_warnings(
    tmp_path: Path, status: str
) -> None:
    store = _movie_store(tmp_path, _MOVIE_MIXED_TOML, status=status)
    reply = task_payload("p", "m1", store.path)
    assert reply["status"] == "failed"
    assert [scene["id"] for scene in reply["scenes"]] == ["s1", "s2", "s3", "s4"]
    assert reply["warnings"] == [_IMAGE_RETIRING, _RETIRING]


@pytest.mark.asyncio
async def test_queued_movie_tasks_get_result_carries_the_warning(tmp_path: Path) -> None:
    store = _movie_store(tmp_path, _MOVIE_MIXED_TOML, status="completed")
    ext = TasksExtension(data_store=store)
    reply = await ext._handle_get_task(None, GetTaskRequestParams(task_id="m1"))  # pyright: ignore[reportPrivateUsage]
    assert reply["result"]["structuredContent"]["warnings"] == [_IMAGE_RETIRING, _RETIRING]


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_movie_task_omits_warnings_when_no_used_model_is_retiring(
    tmp_path: Path, status: str
) -> None:
    store = _movie_store(tmp_path, _MOVIE_STAYING_TOML, status=status)
    assert "warnings" not in task_payload("p", "m1", store.path)


def test_movie_task_uses_local_snapshot_without_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, date, datetime

    from gflow_cli.api import flow_wire
    from gflow_cli.api.model_catalog import CatalogSnapshot, FamilySnapshot
    from gflow_cli.config import get_settings
    from gflow_cli.services import model_catalog as svc

    pdir = get_settings().profile_subdir("p")
    pdir.mkdir(parents=True, exist_ok=True)
    observed = datetime.now(UTC).replace(microsecond=0)
    snap = CatalogSnapshot(
        observed_at=observed,
        families=(
            FamilySnapshot("nano_banana_pro", date(2026, 12, 30)),
            FamilySnapshot("veo_3_1_fast", None),
        ),
    )
    svc.save_snapshot(pdir, snap)

    async def boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("task_payload must never touch the network")

    monkeypatch.setattr(flow_wire, "read_model_catalog", boom)

    store = _movie_store(tmp_path, _MOVIE_MIXED_TOML, status="completed")
    assert task_payload("p", "m1", store.path)["warnings"] == [
        {"type": "model_retiring", "model": "GEM_PIX_2", "retires_on": "2026-12-30"}
    ]


@pytest.mark.parametrize(
    ("status", "manifest_toml"),
    [
        ("completed", None),
        ("failed", None),
        ("failed", "not = [valid toml"),
    ],
    ids=["completed-missing", "failed-missing", "failed-invalid-toml"],
)
def test_an_unreadable_movie_manifest_does_not_break_the_reply(
    tmp_path: Path, status: str, manifest_toml: str | None
) -> None:
    store = _movie_store(tmp_path, manifest_toml, status=status)
    reply = task_payload("p", "m1", store.path)
    assert reply["status"] == status
    assert "warnings" not in reply
