"""#1035: a failed image download must not lose the generation.

Flow has generated the image and spent the quota; only the local copy failed. Each
surface must leave exactly ONE operation row (FAILED, with the project id) whose output
asset carries the media id, with no local-file row for a file that was never written.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.dto import GeneratedImage, ProjectInfo
from gflow_cli.api.image import Aspect, GenerateImageRequest, Model
from gflow_cli.config import get_settings
from gflow_cli.data.models import OperationStatus
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from tests.cli.test_cli_image import _make_generated_image, _make_i2i_client, _make_t2i_client

PROJECT = "11111111-1111-1111-1111-111111111111"


def _ops(store: DataStore) -> list[Any]:
    return store.conn.execute("SELECT id, status, flow_project_id, mode FROM operations").fetchall()


def _asset(store: DataStore, media_id: str) -> Any:
    return store.conn.execute(
        "SELECT a.id, a.status, a.flow_project_id, oa.operation_id, "
        "(SELECT COUNT(*) FROM local_files lf WHERE lf.asset_id = a.id) AS copies "
        "FROM assets a JOIN operation_assets oa ON oa.asset_id = a.id "
        "WHERE a.flow_media_id = ?",
        (media_id,),
    ).fetchone()


def _assert_one_failed_op_holding(store: DataStore, media_ids: list[str]) -> None:
    ops = _ops(store)
    assert len(ops) == 1, [tuple(o) for o in ops]
    assert ops[0]["status"] == OperationStatus.FAILED.value
    assert ops[0]["flow_project_id"] == PROJECT
    for media_id in media_ids:
        asset = _asset(store, media_id)
        assert asset is not None, f"{media_id} lost"
        assert asset["operation_id"] == ops[0]["id"]
        assert asset["status"] == "ready"
        assert asset["copies"] == 0


# ---------------------------------------------------------------------------
# Recorder
# ---------------------------------------------------------------------------


def _image(media: str) -> GeneratedImage:
    return GeneratedImage(
        media_name=media,
        workflow_id=f"wf-{media}",
        seed=1,
        prompt="p",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_SQUARE",
        fife_url=f"https://flow-content.google/{media}?Signature=abc",
        dimensions=(1024, 1024),
    )


def _record(store: DataStore, tmp_path: Path, images: list[GeneratedImage], paths: list[Path]):
    OperationRecorder(DataRepository(store), prompt_mode="store").record_generated_images(
        profile_name="default",
        profile_dir=tmp_path / "profile_default",
        project=ProjectInfo(project_id=PROJECT, title="t"),
        request=GenerateImageRequest(prompt="p", aspect=Aspect.SQUARE, model=Model.NARWHAL),
        images=images,
        saved_paths=paths,
        input_media_ids=[],
        operation_kind="t2i",
        status=OperationStatus.STARTED,
    )


def test_an_image_with_no_file_still_gets_its_asset_row(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        _record(store, tmp_path, [_image("m1")], [])
        ops = _ops(store)
        assert [o["status"] for o in ops] == ["started"]
        asset = _asset(store, "m1")
        assert asset is not None
        assert asset["copies"] == 0


def test_partial_paths_stay_aligned_with_their_images(tmp_path: Path) -> None:
    first = tmp_path / "first.png"
    first.write_bytes(b"\x89PNG")
    with DataStore.open(tmp_path / "gflow.db") as store:
        _record(store, tmp_path, [_image("m1"), _image("m2")], [first])
        assert _asset(store, "m1")["copies"] == 1
        assert _asset(store, "m2")["copies"] == 0
        path = store.conn.execute(
            "SELECT lf.path FROM local_files lf JOIN assets a ON a.id = lf.asset_id "
            "WHERE a.flow_media_id = 'm1'"
        ).fetchone()["path"]
        assert Path(path) == first.resolve()


# ---------------------------------------------------------------------------
# CLI t2i / i2i
# ---------------------------------------------------------------------------


def _failing_download(client: MagicMock) -> MagicMock:
    client.create_project = AsyncMock(return_value=ProjectInfo(project_id=PROJECT, title="t"))
    client.download_image = AsyncMock(side_effect=PermissionError(13, "Permission denied"))
    client.transport.last_image_route = "migrated"
    return client


def _invoke(args: list[str], client: MagicMock, tmp_path: Path) -> Any:
    from gflow_cli.cli import main

    with (
        patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
        patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
        patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
    ):
        return CliRunner().invoke(main, args)


def _store() -> DataStore:
    return DataStore.open(get_settings().resolved_db_path())


def _assert_recovery_hint(stderr: str, media_id: str) -> None:
    assert media_id in stderr
    assert f"https://flow.google.com/project/{PROJECT}" in stderr
    assert "Signature" not in stderr
    assert "flow-content.google" not in stderr
    assert "?" not in stderr


@pytest.mark.parametrize("as_json", [False, True])
def test_t2i_download_failure_keeps_the_generation(tmp_path: Path, as_json: bool) -> None:
    client = _failing_download(_make_t2i_client(images=[_make_generated_image(media_name="m1")]))
    args = ["image", "t2i", "a cat", "--out", str(tmp_path / "out")]
    result = _invoke([*args, "--json"] if as_json else args, client, tmp_path)

    assert result.exit_code == 1, result.output
    _assert_recovery_hint(result.stderr, "m1")
    if as_json:
        assert "m1" not in result.stdout
    with _store() as store:
        _assert_one_failed_op_holding(store, ["m1"])


def test_an_unwritable_out_exits_11_not_unexpected(tmp_path: Path) -> None:
    """#1091: the real storage error, through the CLI, is classified after the salvage."""
    from gflow_cli.storage import write_asset_async

    blocker = tmp_path / "not-a-dir"
    blocker.write_bytes(b"x")

    async def _download(_img: GeneratedImage, target: Path) -> Path:
        await write_asset_async(blocker / target.name, b"png")
        return target

    client = _failing_download(_make_t2i_client(images=[_make_generated_image(media_name="m4")]))
    client.download_image = AsyncMock(side_effect=_download)
    result = _invoke(["image", "t2i", "a cat", "--out", str(tmp_path / "out")], client, tmp_path)

    assert result.exit_code == 11, result.output
    assert "Unexpected error" not in result.output
    _assert_recovery_hint(result.stderr, "m4")


def test_i2i_download_failure_keeps_the_generation(tmp_path: Path) -> None:
    ref = "ddb6ef97-262d-49f4-8269-4a28c0fae6a2"
    client = _failing_download(_make_i2i_client(images=[_make_generated_image(media_name="m2")]))
    result = _invoke(
        ["image", "i2i", "make it blue", "--ref", ref, "--out", str(tmp_path / "out")],
        client,
        tmp_path,
    )

    assert result.exit_code == 1, result.output
    _assert_recovery_hint(result.stderr, "m2")

    with _store() as store:
        _assert_one_failed_op_holding(store, ["m2"])


def test_the_hint_links_the_labs_host_when_the_image_was_made_there(tmp_path: Path) -> None:
    client = _failing_download(_make_t2i_client(images=[_make_generated_image(media_name="m3")]))
    client.transport.last_image_route = "labs"
    result = _invoke(["image", "t2i", "a cat", "--out", str(tmp_path / "out")], client, tmp_path)

    assert result.exit_code == 1, result.output
    assert f"https://labs.google/fx/tools/flow/project/{PROJECT}" in result.stderr
    assert "flow.google.com" not in result.stderr


def test_an_attribution_failure_records_no_asset(tmp_path: Path) -> None:
    """The guard runs before the download: a collision must never write the id again."""
    with _store() as store:
        _record(store, tmp_path, [_image("m1")], [])
        before = store.conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
    client = _failing_download(_make_t2i_client(images=[_make_generated_image(media_name="m1")]))
    result = _invoke(["image", "t2i", "a cat", "--out", str(tmp_path / "out")], client, tmp_path)

    assert result.exit_code == 26, result.output
    client.download_image.assert_not_called()
    assert "download failed" not in result.stderr
    with _store() as store:
        assert store.conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == before


# ---------------------------------------------------------------------------
# MCP worker
# ---------------------------------------------------------------------------


@pytest.fixture
def temp_db(tmp_path: Path) -> Iterator[DataStore]:
    store = DataStore.open(tmp_path / "worker.db")
    store.conn.execute(
        "INSERT INTO profiles(name, profile_dir, first_seen_at) "
        "VALUES ('default', 'C:/profiles/default', '2026-06-24T00:00:00Z')"
    )
    store.conn.commit()
    try:
        yield store
    finally:
        store.close()


def _worker_client(
    images: list[GeneratedImage], fail_from: int, error: BaseException | None = None
) -> MagicMock:
    """Downloads succeed for the first ``fail_from`` images, then raise."""
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.generate_image = AsyncMock(return_value=images[0])
    client.generate_images_batch = AsyncMock(return_value=images)
    calls: list[int] = []

    async def _download(image: GeneratedImage, target: Path, **_kwargs: Any) -> Path:
        calls.append(1)
        if len(calls) > fail_from:
            raise error or PermissionError(13, "Permission denied")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x89PNG")
        return target

    client.download_image = AsyncMock(side_effect=_download)
    return client


def test_worker_partial_download_completes_with_every_image_at_its_position(
    temp_db: DataStore, tmp_path: Path
) -> None:
    """#1477: one of two files saved is a partial result: the task completes."""
    from gflow_cli.worker.daemon import FlowWorker
    from gflow_cli.worker.queue import QueueRepository

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-1035",
        profile_name="default",
        task_type="t2i",
        payload={
            "prompt": "a cat",
            "count": 2,
            "project_id": PROJECT,
            "out_dir": str(tmp_path / "out"),
            "output_file": str(tmp_path / "out" / "cat.png"),
        },
    )
    worker = FlowWorker("default", str(temp_db.path))
    client = _worker_client([_image("w1"), _image("w2")], fail_from=1)
    with patch("gflow_cli.worker.daemon.FlowApiClient", return_value=client):
        asyncio.run(worker.process_task(task))
    worker.close()

    row = repo.get_task("task-1035")
    assert row is not None
    assert row.status == "completed"
    assert row.flow_media_id == "w1"
    assert isinstance(row.checkpoint, dict)
    assert row.checkpoint["missing_media_ids"] == ["w2"]
    ops = _ops(temp_db)
    assert len(ops) == 1
    assert ops[0]["status"] == OperationStatus.SUCCEEDED.value
    assert ops[0]["flow_project_id"] == PROJECT
    assert _asset(temp_db, "w1")["copies"] == 1
    assert _asset(temp_db, "w2")["copies"] == 0
    path = temp_db.conn.execute(
        "SELECT lf.path FROM local_files lf JOIN assets a ON a.id = lf.asset_id "
        "WHERE a.flow_media_id = 'w1'"
    ).fetchone()["path"]
    assert Path(path).name == "cat_1.png"


def test_mcp_failed_reply_carries_the_media_and_project_id(
    temp_db: DataStore, tmp_path: Path
) -> None:
    from gflow_cli.mcp.image_tools import gflow_generate_image
    from gflow_cli.mcp.tools import _TokenBucket

    client = _worker_client([_image("w1")], fail_from=0)
    with (
        patch("gflow_cli.mcp.tools._rate_limiter", _TokenBucket(capacity=8, refill_rate=0.0)),
        patch("gflow_cli.mcp.tools._resolve_and_validate_profile", return_value="default"),
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=client),
        patch(
            "gflow_cli.mcp.tools.get_settings",
            return_value=MagicMock(
                resolved_db_path=lambda: temp_db.path,
                profile_subdir=lambda _: tmp_path / "profile_default",
                timeout_seconds=30,
            ),
        ),
    ):
        result = asyncio.run(gflow_generate_image(prompt="a cat", project=PROJECT))

    assert result["status"] == "failed", result
    assert result["flow_media_id"] == "w1"
    assert result["flow_project_id"] == PROJECT


# ---------------------------------------------------------------------------
# #1477: some images saved is a partial result, not a failure
# ---------------------------------------------------------------------------


def _second_download_fails(client: MagicMock, error: BaseException | None = None) -> MagicMock:
    client.create_project = AsyncMock(return_value=ProjectInfo(project_id=PROJECT, title="t"))
    client.transport.last_image_route = "migrated"
    calls: list[int] = []

    async def _download(_img: GeneratedImage, target: Path) -> Path:
        calls.append(1)
        if len(calls) > 1:
            raise error or PermissionError(13, "Permission denied")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"\x89PNG")
        return target

    client.download_image = AsyncMock(side_effect=_download)
    return client


def _two_images_client(make: Any) -> MagicMock:
    return _second_download_fails(
        make(
            images=[_make_generated_image(media_name="p1"), _make_generated_image(media_name="p2")]
        )
    )


def _assert_one_succeeded_op_missing_p2(store: DataStore) -> None:
    ops = _ops(store)
    assert len(ops) == 1, [tuple(o) for o in ops]
    assert ops[0]["status"] == OperationStatus.SUCCEEDED.value
    assert _asset(store, "p1")["copies"] == 1
    assert _asset(store, "p2")["copies"] == 0


def test_t2i_partial_download_reports_the_saved_file_and_the_missing_id(tmp_path: Path) -> None:
    import json

    from gflow_cli.api.image import PARTIAL_RESULT_EXIT_CODE

    client = _two_images_client(_make_t2i_client)
    args = ["image", "t2i", "a cat", "--count", "2", "--out", str(tmp_path / "out"), "--json"]
    result = _invoke(args, client, tmp_path)

    assert result.exit_code == PARTIAL_RESULT_EXIT_CODE == 80, result.output
    payload = json.loads(result.stdout)
    assert payload["partial"] is True
    assert payload["requested"] == 2
    assert payload["returned"] == 1
    assert payload["missing_media_ids"] == ["p2"]
    assert payload["charged"] == "no"  # images spend daily quota, not credits
    assert payload["next_action"] == "reconcile"
    assert payload["retryable"] is False
    assert [i["media_name"] for i in payload["images"]] == ["p1"]
    assert Path(payload["images"][0]["local_path"]).is_file()
    assert "p2" in result.stderr
    with _store() as store:
        _assert_one_succeeded_op_missing_p2(store)


def test_i2i_partial_download_prints_the_table_and_names_the_missing_id(tmp_path: Path) -> None:
    ref = "ddb6ef97-262d-49f4-8269-4a28c0fae6a2"
    client = _two_images_client(_make_i2i_client)
    args = ["image", "i2i", "blue", "--ref", ref, "--count", "2", "--out", str(tmp_path / "out")]
    result = _invoke(args, client, tmp_path)

    assert result.exit_code == 80, result.output
    assert "p1" in result.stdout
    assert "p2" in result.stderr
    with _store() as store:
        _assert_one_succeeded_op_missing_p2(store)


def test_no_image_saved_stays_a_failure_naming_every_id(tmp_path: Path) -> None:
    client = _failing_download(
        _make_t2i_client(
            images=[_make_generated_image(media_name="f1"), _make_generated_image(media_name="f2")]
        )
    )
    args = ["image", "t2i", "a cat", "--count", "2", "--out", str(tmp_path / "out")]
    result = _invoke(args, client, tmp_path)

    assert result.exit_code == 1, result.output
    assert "f1" in result.stderr
    assert "f2" in result.stderr
    with _store() as store:
        _assert_one_failed_op_holding(store, ["f1", "f2"])


def _mcp_generate(temp_db: DataStore, tmp_path: Path, client: MagicMock, **kwargs: Any) -> Any:
    from gflow_cli.mcp.image_tools import gflow_generate_image
    from gflow_cli.mcp.tools import _TokenBucket

    settings_mock = MagicMock(
        resolved_db_path=lambda: temp_db.path,
        profile_subdir=lambda _: tmp_path / "profile_default",
        timeout_seconds=30,
        output_dir=tmp_path / "out",
        headless=True,
        transport=None,
        max_credits=None,
        history_prompts="store",
    )
    with (
        patch("gflow_cli.mcp.tools._rate_limiter", _TokenBucket(capacity=8, refill_rate=0.0)),
        patch("gflow_cli.mcp.tools._resolve_and_validate_profile", return_value="default"),
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=client),
        patch("gflow_cli.mcp.tools.get_settings", return_value=settings_mock),
        patch("gflow_cli.worker.daemon.get_settings", return_value=settings_mock),
    ):
        return asyncio.run(gflow_generate_image(prompt="a cat", project=PROJECT, **kwargs))


def _assert_partial_reply(reply: dict[str, Any]) -> None:
    assert reply.get("charged") == "no", reply
    assert reply.get("next_action") == "reconcile", reply
    assert reply["status"] == "completed", reply
    assert reply["partial"] is True
    assert reply["requested"] == 2
    assert reply["returned"] == 1
    assert reply["missing_media_ids"] == ["w2"]
    assert len(reply["files"]) == 1
    assert Path(reply["files"][0]).is_file()


def test_mcp_partial_download_completes_with_the_saved_file(
    temp_db: DataStore, tmp_path: Path
) -> None:
    from gflow_cli.mcp.tools import task_payload

    client = _worker_client([_image("w1"), _image("w2")], fail_from=1)
    reply = _mcp_generate(temp_db, tmp_path, client, count=2, out_file="cat.png")

    _assert_partial_reply(reply)
    # tasks/get reads the same row through task_payload
    _assert_partial_reply(task_payload("default", reply["task_id"], temp_db.path))


def test_mcp_complete_run_carries_no_partial_keys(temp_db: DataStore, tmp_path: Path) -> None:
    client = _worker_client([_image("w1"), _image("w2")], fail_from=2)
    reply = _mcp_generate(temp_db, tmp_path, client, count=2, out_file="cat.png")

    assert reply["status"] == "completed", reply
    assert "partial" not in reply
    assert "missing_media_ids" not in reply
    assert len(reply["files"]) == 2


# ---------------------------------------------------------------------------
# image batch / gflow run
# ---------------------------------------------------------------------------


def test_batch_download_failure_keeps_the_generation(tmp_path: Path) -> None:
    from gflow_cli.image_batch import BatchPromptItem, run_image_batch
    from tests.test_batch_outcomes import FakeClient

    client = FakeClient(fail_generate=set(), fail_download={"a"})
    with DataStore.open(tmp_path / "batch.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        outcomes = asyncio.run(
            run_image_batch(
                profile_dir=tmp_path,
                transport=None,
                prompts=(BatchPromptItem(text="a", index=0),),
                output_dir=tmp_path / "out",
                continue_on_error=True,
                project_title="t",
                client_factory=lambda **_: client,
                jitter_range=(0, 0),
                _profile_name="default",
                _recorder=recorder,
                _command="run",
            )
        )
        assert [o.status for o in outcomes] == ["fail"]
        _assert_one_failed_op_holding(store, ["media-a"])


def test_manifest_batch_download_failure_keeps_the_generation(tmp_path: Path) -> None:
    from gflow_cli.api.dto import BatchSubmissionResult
    from gflow_cli.image_batch import BatchPromptItem, _download_results
    from tests.test_batch_outcomes import FakeClient

    client = FakeClient(fail_generate=set(), fail_download={"a"})
    item = BatchPromptItem(text="a", index=0)
    result = BatchSubmissionResult(
        status="ok", project_id=PROJECT, prompt_idx=0, prompt_hash="h", images=(_image("media-a"),)
    )
    with DataStore.open(tmp_path / "manifest.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        outcomes = asyncio.run(
            _download_results(
                client=client,
                prompts=(item,),
                results=[result],
                output_dir=tmp_path / "out",
                profile_name="default",
                profile_dir=tmp_path,
                recorder=recorder,
            )
        )
        assert [o.status for o in outcomes] == ["fail"]
        assert "scripted download failure" in (outcomes[0].error or "")
        _assert_one_failed_op_holding(store, ["media-a"])

    with DataStore.open(tmp_path / "manifest_fail_fast.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        with pytest.raises(ValueError, match="scripted download failure"):
            asyncio.run(
                _download_results(
                    client=client,
                    prompts=(item,),
                    results=[result],
                    output_dir=tmp_path / "out_ff",
                    profile_name="default",
                    profile_dir=tmp_path,
                    recorder=recorder,
                    continue_on_error=False,
                )
            )
        _assert_one_failed_op_holding(store, ["media-a"])


def test_ctrl_c_after_a_saved_image_stays_on_the_failure_path(tmp_path: Path) -> None:
    """#1477: an interrupt is never a partial result: no exit 80, the op stays STARTED."""
    client = _second_download_fails(
        _make_t2i_client(
            images=[_make_generated_image(media_name="k1"), _make_generated_image(media_name="k2")]
        ),
        KeyboardInterrupt(),
    )
    args = ["image", "t2i", "a cat", "--count", "2", "--out", str(tmp_path / "out")]
    result = _invoke(args, client, tmp_path)

    assert result.exit_code == 130, result.output
    with _store() as store:
        assert [o["status"] for o in _ops(store)] == [OperationStatus.STARTED.value]


@pytest.mark.parametrize("error", [KeyboardInterrupt(), asyncio.CancelledError()])
def test_worker_interrupt_after_a_saved_image_is_not_completed(
    temp_db: DataStore, tmp_path: Path, error: BaseException
) -> None:
    from gflow_cli.worker.daemon import FlowWorker
    from gflow_cli.worker.queue import QueueRepository

    repo = QueueRepository(temp_db)
    task = repo.enqueue_task(
        task_id="task-1477-int",
        profile_name="default",
        task_type="t2i",
        payload={
            "prompt": "a cat",
            "count": 2,
            "project_id": PROJECT,
            "out_dir": str(tmp_path / "out"),
            "output_file": str(tmp_path / "out" / "cat.png"),
        },
    )
    worker = FlowWorker("default", str(temp_db.path))
    client = _worker_client([_image("i1"), _image("i2")], fail_from=1, error=error)
    with (
        patch("gflow_cli.worker.daemon.FlowApiClient", return_value=client),
        pytest.raises(type(error)),
    ):
        asyncio.run(worker.process_task(task))
    worker.close()

    row = repo.get_task("task-1477-int")
    assert row is not None
    assert row.status != "completed"
    assert "missing_media_ids" not in (row.checkpoint or {})
    assert [o["status"] for o in _ops(temp_db)] == [OperationStatus.STARTED.value]
