"""MCP + worker tests for `gflow_edit_video` and `task_type='edit'`."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.video import EditVideoRequest, VideoModel, VideoResult, VideoStatus
from gflow_cli.config import reset_settings
from gflow_cli.data.models import OperationKind, OperationStatus
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.mcp import tools as common
from gflow_cli.mcp import video_edit_tools as edit_tools
from gflow_cli.worker import codec
from gflow_cli.worker.daemon import FlowWorker
from gflow_cli.worker.queue import QueueRepository, QueueTask
from tests.worker.queue_helpers import claim_and_release_task

_PID = "11111111-1111-1111-1111-111111111111"
_MID = "22222222-2222-2222-2222-222222222222"
_WF = "33333333-3333-3333-3333-333333333333"
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
_MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"


def test_codec_decodes_edit_payload_and_warns_retiring(tmp_path: Path) -> None:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    decoded = codec.decode_payload(
        "edit",
        {
            "schema_version": 1,
            "prompt": "warm sunset",
            "source_video": str(clip),
            "model": "omni-flash",
            "resolution": "720p",
            "max_credits": 12,
        },
    )
    assert isinstance(decoded.request, EditVideoRequest)
    assert decoded.request.model is VideoModel.OMNI_FLASH
    assert decoded.request.max_credits == 12

    task = QueueTask(
        task_id="t-1",
        profile_name="p1",
        task_type="edit",
        status="completed",
        payload={"model": "omni-flash"},
        created_at="2026-11-24T00:00:00Z",
    )
    warns = codec.task_warnings(task)
    assert warns["warnings"][0]["type"] == "model_retiring"


def test_codec_returns_prompt_tool_fallback_warning() -> None:
    task = QueueTask(
        task_id="t-2",
        profile_name="p1",
        task_type="t2v",
        status="completed",
        payload={"tool_specs": ["storyboard"]},
        checkpoint={
            "result_warnings": [
                {
                    "type": "prompt_tool_fallback",
                    "tool": "storyboard",
                    "message": "Prompt tool expansion failed; the original prompt was used.",
                }
            ]
        },
    )
    warnings = codec.task_warnings(task)["warnings"]
    assert warnings[0]["type"] == "prompt_tool_fallback"


@pytest.mark.asyncio
async def test_mcp_edit_video_validation_and_confinement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    reset_settings()
    try:
        # Escaping out_file refused pre-queue
        res = await edit_tools.gflow_edit_video(
            source=str(clip), prompt="glow", out_file="../escape.mp4"
        )
        assert res["status"] == "error"
        assert res["error"]["title"] == "Invalid Output"

        # Non-Omni model refused pre-queue
        res = await edit_tools.gflow_edit_video(source=str(clip), prompt="glow", model="veo-lite")
        assert res["status"] == "error"
        assert res["error"]["title"] == "Invalid Video Edit Request"

        # >5 reference_images refused pre-queue
        refs = [str(clip)] * 6
        res = await edit_tools.gflow_edit_video(
            source=str(clip), prompt="glow", reference_images=refs
        )
        assert res["status"] == "error"
        assert res["error"]["title"] == "Invalid Video Edit Request"

        # Missing project for uncatalogued UUID refused
        with (
            patch.object(common, "_resolve_and_validate_profile", return_value="default"),
            patch("gflow_cli.cli_video_extend.default_project", return_value=None),
            patch("gflow_cli.cli_video_extend.lookup_project_in_catalog", return_value=None),
        ):
            res = await edit_tools.gflow_edit_video(source=_MID, prompt="glow")
        assert res["status"] == "error"
        assert res["error"]["title"] == "Missing Project"

        # Valid call enqueues task_type='edit' with confined output_file
        run_mock = AsyncMock(return_value={"status": "completed", "flow_media_id": _MID})
        with (
            patch.object(common, "_resolve_and_validate_profile", return_value="default"),
            patch("gflow_cli.cli_video_extend.default_project", return_value=_PID),
            patch.object(common, "_run_generation_task", run_mock),
        ):
            res = await edit_tools.gflow_edit_video(
                source=str(clip),
                prompt="glow",
                resolution="720p",
                max_credits=15,
                out_file="sub/edited.mp4",
            )
        assert res["status"] == "completed"
        call_kw = run_mock.call_args.kwargs
        assert call_kw["task_type"] == "edit"
        assert call_kw["payload"]["source_video"] == str(clip.resolve())
        assert call_kw["payload"]["output_file"] == str((out_dir / "sub" / "edited.mp4").resolve())
        assert call_kw["payload"]["max_credits"] == 15

        # Mixed [catalog_uuid, local_path]: the UUID resolves to its catalogued file before
        # the queue, in the caller's order (the worker reads local paths only).
        ref_a = tmp_path / "catalog_a.png"
        ref_b = tmp_path / "local_b.png"
        ref_a.write_bytes(_PNG_BYTES)
        ref_b.write_bytes(_PNG_BYTES)
        run_mock.reset_mock()
        with (
            patch.object(common, "_resolve_and_validate_profile", return_value="default"),
            patch("gflow_cli.cli_video_extend.default_project", return_value=_PID),
            patch.object(common, "_resolve_ref_local_path", return_value=(str(ref_a), None)),
            patch.object(common, "_run_generation_task", run_mock),
        ):
            res = await edit_tools.gflow_edit_video(
                source=str(clip), prompt="glow", reference_images=[_MID, str(ref_b)]
            )
        assert res["status"] == "completed"
        assert run_mock.call_args.kwargs["payload"]["reference_images"] == [
            str(ref_a),
            str(ref_b.resolve()),
        ]

        # An empty prompt is refused before the queue, like the CLI's
        res = await edit_tools.gflow_edit_video(source=str(clip), prompt="  ")
        assert res["status"] == "error"
        assert res["error"]["title"] == "Invalid Video Edit Request"
    finally:
        reset_settings()


@pytest.mark.asyncio
@pytest.mark.parametrize("creates_project", [False, True])
async def test_worker_processes_edit_task_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, creates_project: bool
) -> None:
    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    dl = tmp_path / "dl.mp4"
    dest = tmp_path / "out" / "edited.mp4"
    clip.write_bytes(_MP4_BYTES)
    dl.write_bytes(_MP4_BYTES)

    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path / "out"))
    reset_settings()

    class _FakeClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def create_project(self, *, title: str) -> ProjectInfo:
            # #1784: Flow kept its default title; the task must say so.
            return ProjectInfo(_PID, "Flow default", title_unconfirmed=True)

        async def edit_video(self, **kwargs: Any) -> VideoResult:
            if kwargs.get("on_started"):
                from gflow_cli.api.video import VideoStarted

                kwargs["on_started"](VideoStarted(media_id=_MID, project_id=_PID, workflow_id=_WF))
            return VideoResult(
                status=VideoStatus(media_id=_MID, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=dl,
                project_id=_PID,
                workflow_id=_WF,
                quoted_credits=9,
            )

    project = {"project_name": "Reel"} if creates_project else {"project_id": _PID}
    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-1",
                profile_name="p1",
                task_type="edit",
                payload={
                    "schema_version": 1,
                    "prompt": "lantern glow",
                    "source_video": str(clip),
                    **project,
                    "model": "omni-1.2",
                    "output_file": str(dest),
                },
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-1", "worker:test")
            assert task is not None
            with patch("gflow_cli.worker.daemon.FlowApiClient", _FakeClient):
                await worker.process_task(task)
            done = worker.repo.get_task("edit-1")
            assert done is not None
            assert done.status == "completed"
            assert done.flow_media_id == _MID
            assert dest.is_file()
            op = DataRepository(worker.db).get_operation_for_output_asset(
                "p1", _MID, OperationKind.EDIT
            )
            assert op is not None
            assert op.status == OperationStatus.SUCCEEDED
            warned = [
                w["project_id"]
                for w in codec.task_warnings(done).get("warnings", [])
                if w["type"] == "project_title_unconfirmed"
            ]
            assert warned == ([_PID] if creates_project else [])
        finally:
            worker.close()
    finally:
        reset_settings()


@pytest.mark.asyncio
async def test_worker_refuses_an_unsupported_file_before_creating_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exit 11, charged no, and no empty project left behind (the extend task's order)."""
    db_path = tmp_path / "gflow.db"
    not_a_video = tmp_path / "notes.mp4"
    not_a_video.write_text("plain text, not a container")
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    created: list[str] = []

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def create_project(self, *, title: str) -> Any:
            created.append(title)
            raise AssertionError("no project may be created for a refused file")

    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-bad",
                profile_name="p1",
                task_type="edit",
                payload={"schema_version": 1, "prompt": "glow", "source_video": str(not_a_video)},
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-bad", "worker:test")
            assert task is not None
            with patch("gflow_cli.worker.daemon.FlowApiClient", _Client):
                await worker.process_task(task)
            done = worker.repo.get_task("edit-bad")
            assert done is not None
            assert done.status == "failed"
            assert done.error is not None
            assert done.error["exit_code"] == 11
            assert done.error["charged"] == "no"
            assert created == []
            # The failure is recorded with the edit's own request (its model), not as anonymous.
            row = worker.db.conn.execute(
                "SELECT model, status FROM operations WHERE mode = 'edit'"
            ).fetchone()
            assert row is not None
            assert tuple(row) == (VideoModel.OMNI_1_2_FLASH.value, "failed")
        finally:
            worker.close()
    finally:
        reset_settings()


@pytest.mark.parametrize(
    "bad",
    [
        {"aspect": 16},
        {"model": 3},
        {"resolution": 720},
        {"source_media_id": 7},
        {"source_video": ["a.mp4"]},
        {"max_credits": 1.5},
        {"max_credits": True},
        {"reference_images": "ref.png"},
        {"reference_images": [3]},
        {"project_id": 1},
        {"output_file": {"p": 1}},
        {"prompt": 5},
        {"count": "4"},
        {"count": True},
        {"count": 0},
        {"count": 5},
    ],
    ids=lambda d: next(iter(d)) + "-" + type(next(iter(d.values()))).__name__,
)
def test_an_edit_payload_with_a_wrong_type_is_a_queue_schema_error(bad: dict[str, object]) -> None:
    from gflow_cli.errors import EXIT_CODE_MAP, QueueSchemaError

    payload = {"prompt": "go", "source_video": "clip.mp4", **bad}
    if "source_media_id" in bad:
        payload.pop("source_video")
    with pytest.raises(QueueSchemaError):
        codec.decode_payload("edit", payload)
    assert EXIT_CODE_MAP[QueueSchemaError] == 30


def test_an_edit_payload_without_a_model_decodes_to_the_default() -> None:
    from gflow_cli.api.video import EDIT_DEFAULT_MODEL

    decoded = codec.decode_payload("edit", {"prompt": "go", "source_video": "clip.mp4"})
    assert isinstance(decoded.request, EditVideoRequest)
    assert decoded.request.model is EDIT_DEFAULT_MODEL


@pytest.mark.asyncio
async def test_mcp_refuses_references_on_an_existing_clip_before_the_queue(
    tmp_path: Path,
) -> None:
    ref = tmp_path / "ref.png"
    ref.write_bytes(_PNG_BYTES)
    run_mock = AsyncMock()
    with patch.object(common, "_run_generation_task", run_mock):
        res = await edit_tools.gflow_edit_video(
            source=_MID, prompt="add snow", project=_PID, reference_images=[str(ref)]
        )
    assert res["status"] == "error"
    assert res["error"]["type"] == "https://gflow-cli.dev/errors/configuration"  # exit 11
    assert res["error"]["charged"] == "no"
    assert "not ported" in res["error"]["detail"]
    run_mock.assert_not_called()


@pytest.mark.asyncio
async def test_worker_refuses_references_on_an_existing_clip_before_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "gflow.db"
    ref = tmp_path / "ref.png"
    ref.write_bytes(_PNG_BYTES)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    opened: list[str] = []

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            opened.append("client")

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-refs",
                profile_name="p1",
                task_type="edit",
                payload={
                    "schema_version": 1,
                    "prompt": "snow",
                    "source_media_id": _MID,
                    "project_id": _PID,
                    "reference_images": [str(ref)],
                },
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-refs", "worker:test")
            assert task is not None
            with patch("gflow_cli.worker.daemon.FlowApiClient", _Client):
                await worker.process_task(task)
            done = worker.repo.get_task("edit-refs")
            assert done is not None
            assert done.status == "failed"
            assert done.error is not None
            assert done.error["exit_code"] == 11
            assert done.error["charged"] == "no"
            assert opened == []  # no browser, no project
        finally:
            worker.close()
    finally:
        reset_settings()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["raised", "returned"])
async def test_a_failed_queued_edit_records_the_prompt_its_tool_rewrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    from gflow_cli.errors import TransportTimeoutError

    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_HISTORY_PROMPTS", "store")
    reset_settings()
    monkeypatch.setattr(
        "gflow_cli._cli_helpers.apply_tool_option",
        lambda prompt, _specs, **_kw: (f"rewritten: {prompt}", prompt, None),
    )

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **_kwargs: Any) -> VideoResult:
            if route == "returned":
                return VideoResult(
                    status=VideoStatus(media_id=_MID, status="MEDIA_GENERATION_STATUS_FAILED"),
                    local_path=None,
                    project_id=_PID,
                )
            raise TransportTimeoutError(detail="no reply")

    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-tool",
                profile_name="p1",
                task_type="edit",
                payload={
                    "schema_version": 1,
                    "prompt": "glow",
                    "source_video": str(clip),
                    "project_id": _PID,
                    "tool_specs": ["creative-director"],
                },
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-tool", "worker:test")
            assert task is not None
            with patch("gflow_cli.worker.daemon.FlowApiClient", _Client):
                await worker.process_task(task)
            rows = worker.db.conn.execute(
                "SELECT prompt, expanded_prompt FROM operations WHERE mode = 'edit'"
            ).fetchall()
            # As a success records it: the user's prompt, and what the tool sent. One edit
            # is one row, whether Flow raised or reported the failure (#2066).
            assert [tuple(row) for row in rows] == [("glow", "rewritten: glow")]
            if route == "returned":  # the clip Flow named is not left pending
                asset = DataRepository(worker.db).get_asset_by_flow_media_id("p1", _MID)
                assert asset is not None
                assert asset.status == "MEDIA_GENERATION_STATUS_FAILED"
        finally:
            worker.close()
    finally:
        reset_settings()


@pytest.mark.asyncio
async def test_a_queued_edit_that_fails_before_submit_still_reports_the_tool_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.errors import TransportTimeoutError

    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()

    def _apply(prompt: str, _specs: Any, *, warning_sink: Any = None, **_kw: Any) -> Any:
        if warning_sink is not None:
            warning_sink.append(
                {"type": "prompt_tool_fallback", "tool": "storyboard", "message": "m"}
            )
        return prompt, None, None

    monkeypatch.setattr("gflow_cli._cli_helpers.apply_tool_option", _apply)

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **_kwargs: Any) -> VideoResult:
            raise TransportTimeoutError(detail="no reply")  # before any submit checkpoint

    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-warn",
                profile_name="p1",
                task_type="edit",
                payload={
                    "schema_version": 1,
                    "prompt": "glow",
                    "source_video": str(clip),
                    "project_id": _PID,
                    "tool_specs": ["storyboard"],
                },
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-warn", "worker:test")
            assert task is not None
            with patch("gflow_cli.worker.daemon.FlowApiClient", _Client):
                await worker.process_task(task)
            failed = worker.repo.get_task("edit-warn")
            assert failed is not None
            assert failed.status == "failed"
            warnings = codec.task_warnings(failed)["warnings"]
            assert [w["type"] for w in warnings] == ["prompt_tool_fallback"]
        finally:
            worker.close()
    finally:
        reset_settings()


@pytest.mark.asyncio
async def test_generate_video_refuses_a_clip_reference_naming_gflow_edit_video(
    tmp_path: Path,
) -> None:
    """#1540: a clip in r2v ``reference_images`` is a 400 that routes the agent to the edit."""
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    ref = tmp_path / "ref.png"
    ref.write_bytes(_PNG_BYTES)
    run_mock = AsyncMock()
    with patch.object(common, "_run_generation_task", run_mock):
        res = await common.gflow_generate_video(
            prompt="glow", mode="r2v", reference_images=[str(clip), str(ref)], project=_PID
        )
    assert res["status"] == "error"
    assert res["error"]["status"] == 400
    assert "gflow_edit_video" in res["error"]["detail"]
    run_mock.assert_not_called()


def test_codec_decodes_edit_payload_with_count(tmp_path: Path) -> None:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    decoded = codec.decode_payload(
        "edit",
        {"schema_version": 1, "prompt": "glow", "source_video": str(clip), "count": 4},
    )
    assert isinstance(decoded.request, EditVideoRequest)
    assert decoded.request.count == 4


@pytest.mark.asyncio
async def test_mcp_edit_video_forwards_count_and_refuses_existing_clip(tmp_path: Path) -> None:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    run_mock = AsyncMock(return_value={"status": "completed"})
    with (
        patch.object(common, "_resolve_and_validate_profile", return_value="default"),
        patch("gflow_cli.cli_video_extend.default_project", return_value=_PID),
        patch.object(common, "_run_generation_task", run_mock),
    ):
        res = await edit_tools.gflow_edit_video(
            source=str(clip), prompt="glow", count=4, project=_PID
        )
        assert res["status"] == "completed", res
        assert res["params"]["count"] == 4
        assert run_mock.await_args is not None
        assert run_mock.await_args.kwargs["payload"]["count"] == 4

        run_mock.reset_mock()
        refused = await edit_tools.gflow_edit_video(
            source=_MID, prompt="glow", count=2, project=_PID
        )
        assert refused["status"] == "error"
        assert refused["error"]["type"] == "https://gflow-cli.dev/errors/flow-host-migrated"
        assert refused["error"]["charged"] == "no"
        assert "count 2" in refused["error"]["detail"]
        run_mock.assert_not_called()


@pytest.mark.asyncio
async def test_a_single_clip_edit_creates_nothing_through_a_link_leaving_the_output_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2036: the parent can become a link after the preflight accepted the path."""
    out, outside = tmp_path / "out", tmp_path / "outside"
    out.mkdir()
    outside.mkdir()
    clip, dl = tmp_path / "in.mp4", tmp_path / "dl.mp4"
    clip.write_bytes(_MP4_BYTES)
    dl.write_bytes(_MP4_BYTES)
    db_path = tmp_path / "gflow.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out))
    reset_settings()

    def link_out_of_the_root() -> None:
        link = out / "sub"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                capture_output=True,
                check=True,
            )

    class _FakeClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **_kwargs: Any) -> VideoResult:
            link_out_of_the_root()
            return VideoResult(
                status=VideoStatus(media_id=_MID, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=dl,
                project_id=_PID,
                workflow_id=_WF,
            )

    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-link",
                profile_name="p1",
                task_type="edit",
                payload={
                    "schema_version": 1,
                    "prompt": "lantern glow",
                    "source_video": str(clip),
                    "project_id": _PID,
                    "model": "omni-1.2",
                    "output_file": str(out / "sub" / "new" / "edited.mp4"),
                },
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-link", "worker:test")
            assert task is not None
            with patch("gflow_cli.worker.daemon.FlowApiClient", _FakeClient):
                await worker.process_task(task)
            done = worker.repo.get_task("edit-link")
        finally:
            worker.close()
    finally:
        reset_settings()
    assert done is not None
    assert done.status == "failed"
    assert done.error is not None
    assert "outside the configured output directory" in str(done.error)
    assert done.error["charged"] == "yes"
    assert list(outside.iterdir()) == []


@pytest.mark.asyncio
async def test_worker_completes_partial_multi_variant_edit_and_relocates_numbered_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    out_target = tmp_path / "edited.mp4"
    dl2 = tmp_path / "tmp_2.mp4"
    dl4 = tmp_path / "tmp_4.mp4"
    dl2.write_bytes(_MP4_BYTES)
    dl4.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **kwargs: Any) -> VideoResult:
            assert kwargs["req"].count == 4
            v1 = VideoResult(
                status=VideoStatus(
                    media_id="1" * 8 + "-2222-2222-2222-222222222222",
                    status="MEDIA_GENERATION_STATUS_FAILED",
                    error_message="safety",
                ),
                local_path=None,
                project_id=_PID,
                workflow_id=_WF,
            )
            v2 = VideoResult(
                status=VideoStatus(
                    media_id="2" * 8 + "-2222-2222-2222-222222222222",
                    status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
                ),
                local_path=dl2,
                project_id=_PID,
                workflow_id=_WF,
            )
            v3 = VideoResult(
                status=VideoStatus(
                    media_id="3" * 8 + "-2222-2222-2222-222222222222",
                    status="MEDIA_GENERATION_STATUS_FAILED",
                    error_message="dropped",
                ),
                local_path=None,
                project_id=_PID,
                workflow_id=_WF,
            )
            v4 = VideoResult(
                status=VideoStatus(
                    media_id="4" * 8 + "-2222-2222-2222-222222222222",
                    status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
                ),
                local_path=dl4,
                project_id=_PID,
                workflow_id=_WF,
            )
            return VideoResult(
                status=v2.status,
                local_path=dl2,
                project_id=_PID,
                workflow_id=_WF,
                quoted_credits=20,
                variants=(v1, v2, v3, v4),
            )

    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-multi",
                profile_name="p1",
                task_type="edit",
                payload={
                    "schema_version": 1,
                    "prompt": "glow",
                    "source_video": str(clip),
                    "project_id": _PID,
                    "count": 4,
                    "output_file": str(out_target),
                },
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-multi", "worker:test")
            assert task is not None
            with patch("gflow_cli.worker.daemon.FlowApiClient", _Client):
                await worker.process_task(task)
            done = worker.repo.get_task("edit-multi")
            assert done is not None
            assert done.status == "completed"
            assert done.flow_media_id == "2" * 8 + "-2222-2222-2222-222222222222"
            assert (tmp_path / "edited_2.mp4").is_file()
            assert (tmp_path / "edited_4.mp4").is_file()
            assert not (tmp_path / "edited_1.mp4").exists()
            assert not (tmp_path / "edited_3.mp4").exists()
            op_counts = worker.db.conn.execute(
                "SELECT status, COUNT(*) FROM operations WHERE mode = 'edit' "
                "GROUP BY status ORDER BY status"
            ).fetchall()
            assert [tuple(r) for r in op_counts] == [("failed", 2), ("succeeded", 2)]
            asset_rows = worker.db.conn.execute(
                "SELECT flow_media_id, status FROM assets ORDER BY flow_media_id"
            ).fetchall()
            assert [tuple(r) for r in asset_rows] == [
                ("1" * 8 + "-2222-2222-2222-222222222222", "MEDIA_GENERATION_STATUS_FAILED"),
                ("2" * 8 + "-2222-2222-2222-222222222222", "MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                ("3" * 8 + "-2222-2222-2222-222222222222", "MEDIA_GENERATION_STATUS_FAILED"),
                ("4" * 8 + "-2222-2222-2222-222222222222", "MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            ]
            reply = common.task_payload("p1", "edit-multi", db_path)
            assert reply["status"] == "completed"
            assert reply["files"] == [
                str(tmp_path / "edited_2.mp4"),
                str(tmp_path / "edited_4.mp4"),
            ]
            assert reply["partial"] is True
            assert reply["requested"] == 4
            assert reply["returned"] == 2
            assert reply["failed_count"] == 2
            assert [r["outcome"] for r in reply["results"]] == [
                "failed",
                "succeeded",
                "failed",
                "succeeded",
            ]
            assert reply["missing_media_ids"] == [
                "1" * 8 + "-2222-2222-2222-222222222222",
                "3" * 8 + "-2222-2222-2222-222222222222",
            ]
            assert reply["charged"] == "yes"
            assert reply["next_action"] == "reconcile"
        finally:
            worker.close()
    finally:
        reset_settings()


@pytest.mark.asyncio
async def test_worker_full_multi_variant_edit_returns_all_files_without_partial_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    out_target = tmp_path / "edited.mp4"
    dl1 = tmp_path / "tmp_1.mp4"
    dl2 = tmp_path / "tmp_2.mp4"
    dl1.write_bytes(_MP4_BYTES)
    dl2.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **kwargs: Any) -> VideoResult:
            assert kwargs["req"].count == 2
            v1 = VideoResult(
                status=VideoStatus(
                    media_id="1" * 8 + "-2222-2222-2222-222222222222",
                    status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
                ),
                local_path=dl1,
                project_id=_PID,
                workflow_id=_WF,
            )
            v2 = VideoResult(
                status=VideoStatus(
                    media_id="2" * 8 + "-2222-2222-2222-222222222222",
                    status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
                ),
                local_path=dl2,
                project_id=_PID,
                workflow_id=_WF,
            )
            return VideoResult(
                status=v1.status,
                local_path=dl1,
                project_id=_PID,
                workflow_id=_WF,
                quoted_credits=10,
                variants=(v1, v2),
            )

    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-full-2",
                profile_name="p1",
                task_type="edit",
                payload={
                    "schema_version": 1,
                    "prompt": "glow",
                    "source_video": str(clip),
                    "project_id": _PID,
                    "count": 2,
                    "output_file": str(out_target),
                },
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-full-2", "worker:test")
            assert task is not None
            with patch("gflow_cli.worker.daemon.FlowApiClient", _Client):
                await worker.process_task(task)
            reply = common.task_payload("p1", "edit-full-2", db_path)
            assert reply["status"] == "completed"
            assert reply["files"] == [
                str(tmp_path / "edited_1.mp4"),
                str(tmp_path / "edited_2.mp4"),
            ]
            assert reply["requested"] == 2
            assert reply["returned"] == 2
            assert reply["failed_count"] == 0
            assert [r["outcome"] for r in reply["results"]] == ["succeeded", "succeeded"]
            assert "partial" not in reply
        finally:
            worker.close()
    finally:
        reset_settings()


def test_codec_task_partial_flags_short_edit_batch_without_missing_ids() -> None:
    task = QueueTask(
        task_id="edit-short",
        profile_name="p1",
        task_type="edit",
        status="completed",
        payload={"count": 4},
        checkpoint={
            "phase": "completed",
            "media_ids": ["m1", "m2"],
            "missing_media_ids": [],
        },
        created_at="2026-12-10T00:00:00Z",
    )
    assert codec.task_partial(task) == {
        "partial": True,
        "requested": 4,
        "returned": 2,
        "missing_media_ids": [],
        "charged": "yes",
        "next_action": "reconcile",
        "retryable": False,
    }


@pytest.mark.asyncio
async def test_mcp_preflight_refuses_directory_and_symlink_escape_for_numbered_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    out_dir = tmp_path / "outputs"
    out_dir.mkdir()
    outside = tmp_path / "outside.mp4"
    (out_dir / "escape_2.mp4").symlink_to(outside)
    (out_dir / "dir_2.mp4").mkdir()
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    reset_settings()
    try:
        res_sym = await edit_tools.gflow_edit_video(
            source=str(clip), prompt="glow", count=2, out_file="escape.mp4"
        )
        assert res_sym["status"] == "error"
        assert res_sym["error"]["title"] == "Invalid Output"

        res_dir = await edit_tools.gflow_edit_video(
            source=str(clip), prompt="glow", count=2, out_file="dir.mp4"
        )
        assert res_dir["status"] == "error"
        assert res_dir["error"]["title"] == "Invalid Output"
    finally:
        reset_settings()


@pytest.mark.asyncio
async def test_worker_recording_error_and_download_error_mark_partial_and_preserve_asset_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.data import recorder as rec_mod
    from gflow_cli.errors import DataStoreError

    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    dl1 = tmp_path / "tmp_1.mp4"
    dl1.write_bytes(_MP4_BYTES)
    dl3 = tmp_path / "tmp_3.mp4"
    dl3.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    reset_settings()

    m1 = "1" * 8 + "-2222-2222-2222-222222222222"
    m2 = "2" * 8 + "-2222-2222-2222-222222222222"
    m3 = "3" * 8 + "-2222-2222-2222-222222222222"

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **_kwargs: Any) -> VideoResult:
            v1 = VideoResult(
                status=VideoStatus(media_id=m1, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=dl1,
                project_id=_PID,
                workflow_id=_WF,
            )
            # Flow completed m2, but its download failed separately.
            v2 = VideoResult(
                status=VideoStatus(media_id=m2, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=None,
                project_id=_PID,
                workflow_id=_WF,
                download_error="transfer reset",
            )
            # Flow completed & downloaded m3, but DB recording raises DataStoreError.
            v3 = VideoResult(
                status=VideoStatus(media_id=m3, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=dl3,
                project_id=_PID,
                workflow_id=_WF,
            )
            return VideoResult(
                status=v1.status,
                local_path=dl1,
                project_id=_PID,
                workflow_id=_WF,
                variants=(v1, v2, v3),
            )

    orig_record = rec_mod.OperationRecorder.record_completed_video

    def flaky_record(self: Any, **kwargs: Any) -> None:
        if kwargs["result"].status.media_id == m3:
            raise DataStoreError(detail="disk full during catalog write")
        orig_record(self, **kwargs)

    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-partial-record",
                profile_name="p1",
                task_type="edit",
                payload={
                    "schema_version": 1,
                    "prompt": "glow",
                    "source_video": str(clip),
                    "project_id": _PID,
                    "count": 3,
                    "output_file": str(out_dir / "edited.mp4"),
                },
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-partial-record", "worker:test")
            assert task is not None
            with (
                patch("gflow_cli.worker.daemon.FlowApiClient", _Client),
                patch.object(rec_mod.OperationRecorder, "record_completed_video", flaky_record),
            ):
                await worker.process_task(task)
            reply = common.task_payload("p1", "edit-partial-record", db_path)
            assert reply["status"] == "completed"
            assert reply["files"] == [str(out_dir / "edited_1.mp4")]
            assert reply["partial"] is True
            assert reply["requested"] == 3
            assert reply["returned"] == 1
            assert reply["missing_media_ids"] == [m2, m3]
            m2_asset = DataRepository(worker.db).get_asset_by_flow_media_id("p1", m2)
            assert m2_asset is not None
            assert m2_asset.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
            assert m2_asset.local_files == []
            m2_op = DataRepository(worker.db).get_operation_for_output_asset(
                "p1", m2, OperationKind.EDIT
            )
            assert m2_op is not None
            assert m2_op.status == OperationStatus.FAILED
        finally:
            worker.close()
    finally:
        reset_settings()


@pytest.mark.asyncio
async def test_mcp_edit_video_validates_count_before_out_file_confinement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(_MP4_BYTES)
    (out_dir / "edited_1.mp4").symlink_to(outside)
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    reset_settings()
    try:
        res_range = await edit_tools.gflow_edit_video(
            source=str(clip), prompt="glow", count=99, out_file="edited.mp4"
        )
        assert res_range["status"] == "error"
        assert res_range["error"]["title"] == "Invalid Video Edit Request"

        res_float = await edit_tools.gflow_edit_video(
            source=str(clip),
            prompt="glow",
            count=2.0,  # type: ignore[arg-type]
            out_file="edited.mp4",
        )
        assert res_float["status"] == "error"
        assert res_float["error"]["title"] == "Invalid Video Edit Request"
    finally:
        reset_settings()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 2])
async def test_mcp_edit_video_refuses_regular_file_parent_pre_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "file_parent").write_bytes(b"occupied")
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    reset_settings()
    try:
        res = await edit_tools.gflow_edit_video(
            source=str(clip), prompt="glow", count=count, out_file="file_parent/edited.mp4"
        )
        assert res["status"] == "error"
        assert res["error"]["title"] == "Invalid Output"
        assert res["error"]["charged"] == "no"
        assert "not a directory" in res["error"]["detail"]
    finally:
        reset_settings()


def test_record_completed_video_redacts_download_error_and_preserves_non_terminal_started(
    tmp_path: Path,
) -> None:
    from gflow_cli.api.video import VideoStarted
    from gflow_cli.data.recorder import OperationRecorder

    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    m_dl = "4" * 8 + "-2222-2222-2222-222222222222"
    m_live = "5" * 8 + "-2222-2222-2222-222222222222"
    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        repo.upsert_profile("p1", tmp_path / "profile_p1")
        recorder = OperationRecorder(repo, prompt_mode="redacted")
        req = EditVideoRequest(prompt="secret prompt", source_video=clip, count=2)

        recorder.record_started_video(
            profile_name="p1",
            profile_dir=tmp_path / "profile_p1",
            request=req,
            started=VideoStarted(media_id=m_dl, project_id=_PID, workflow_id=_WF),
        )
        recorder.record_completed_video(
            profile_name="p1",
            _profile_dir=tmp_path / "profile_p1",
            request=req,
            result=VideoResult(
                status=VideoStatus(media_id=m_dl, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=None,
                project_id=_PID,
                workflow_id=_WF,
                download_error="private https://signed.invalid/secret.mp4",
            ),
        )
        dl_op = repo.get_operation_for_output_asset("p1", m_dl, OperationKind.EDIT)
        assert dl_op is not None
        assert dl_op.status == OperationStatus.FAILED
        assert dl_op.error_detail is not None
        assert dl_op.error_detail.startswith("sha256:")
        assert "secret.mp4" not in dl_op.error_detail

        recorder.record_started_video(
            profile_name="p1",
            profile_dir=tmp_path / "profile_p1",
            request=req,
            started=VideoStarted(media_id=m_live, project_id=_PID, workflow_id=_WF),
        )
        recorder.record_completed_video(
            profile_name="p1",
            _profile_dir=tmp_path / "profile_p1",
            request=req,
            result=VideoResult(
                status=VideoStatus(media_id=m_live, status="MEDIA_GENERATION_STATUS_ACTIVE"),
                local_path=None,
                project_id=_PID,
                workflow_id=_WF,
            ),
        )
        live_op = repo.get_operation_for_output_asset("p1", m_live, OperationKind.EDIT)
        assert live_op is not None
        assert live_op.status == OperationStatus.STARTED


@pytest.mark.asyncio
async def test_worker_relocation_failure_exposes_fallback_files_and_non_terminal_raises_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.errors import FlowApiError
    from gflow_cli.worker.daemon import _finalize_multi_edit_checkpoint

    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    dl1 = tmp_path / "tmp_1.mp4"
    dl2 = tmp_path / "tmp_2.mp4"
    dl1.write_bytes(_MP4_BYTES)
    dl2.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    reset_settings()

    m1 = "1" * 8 + "-2222-2222-2222-222222222222"
    m2 = "2" * 8 + "-2222-2222-2222-222222222222"

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **_kwargs: Any) -> VideoResult:
            # Created after pre-submit check passes to exercise post-submit relocation failure.
            (out_dir / "edited_2.mp4").mkdir()
            v1 = VideoResult(
                status=VideoStatus(media_id=m1, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=dl1,
                project_id=_PID,
                workflow_id=_WF,
            )
            v2 = VideoResult(
                status=VideoStatus(media_id=m2, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=dl2,
                project_id=_PID,
                workflow_id=_WF,
            )
            return VideoResult(
                status=v1.status,
                local_path=dl1,
                project_id=_PID,
                workflow_id=_WF,
                variants=(v1, v2),
            )

    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-fallback-files",
                profile_name="p1",
                task_type="edit",
                payload={
                    "schema_version": 1,
                    "prompt": "glow",
                    "source_video": str(clip),
                    "project_id": _PID,
                    "count": 2,
                    "output_file": str(out_dir / "edited.mp4"),
                },
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-fallback-files", "worker:test")
            assert task is not None
            with patch("gflow_cli.worker.daemon.FlowApiClient", _Client):
                await worker.process_task(task)
            reply = common.task_payload("p1", "edit-fallback-files", db_path)
            assert reply["status"] == "completed"
            assert reply["files"] == [str(out_dir / "edited_1.mp4")]
            assert reply["fallback_files"] == [str(dl2)]
            assert reply["missing_media_ids"] == [m2]
            assert reply["partial"] is True
            assert reply["charged"] == "yes"
        finally:
            worker.close()

        non_term = VideoResult(
            status=VideoStatus(media_id=m1, status="MEDIA_GENERATION_STATUS_ACTIVE"),
            local_path=None,
            variants=(
                VideoResult(
                    status=VideoStatus(media_id=m1, status="MEDIA_GENERATION_STATUS_ACTIVE"),
                    local_path=None,
                ),
                VideoResult(
                    status=VideoStatus(media_id=m2, status="MEDIA_GENERATION_STATUS_PENDING"),
                    local_path=None,
                ),
            ),
        )
        with pytest.raises(FlowApiError) as exc_info:
            _finalize_multi_edit_checkpoint(
                non_term, m1, set(), claimant="worker:test", project_id=_PID
            )
        assert exc_info.value.charged == "maybe"
        assert exc_info.value.next_action == "reconcile"
        assert exc_info.value.retryable is False
        assert getattr(exc_info.value, "completed_media_ids", None) == [m1, m2]
    finally:
        reset_settings()


@pytest.mark.asyncio
async def test_worker_atomic_checkpoint_commit_failure_does_not_complete_with_stale_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.dto import GenerationCheckpoint
    from gflow_cli.errors import DataStoreError

    db_path = tmp_path / "gflow.db"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    dl1 = tmp_path / "tmp_1.mp4"
    dl1.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    reset_settings()
    m1 = "1" * 8 + "-2222-2222-2222-222222222222"

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **kwargs: Any) -> VideoResult:
            obs = kwargs.get("on_checkpoint")
            if obs is not None:
                obs(GenerationCheckpoint(phase="submit_attempted"))
                obs(
                    GenerationCheckpoint(
                        phase="remote_started",
                        media_ids=(m1,),
                        workflow_ids=(_WF,),
                    )
                )
            v1 = VideoResult(
                status=VideoStatus(media_id=m1, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=dl1,
                project_id=_PID,
                workflow_id=_WF,
            )
            v2 = VideoResult(
                status=VideoStatus(
                    media_id="2" * 8 + "-2222-2222-2222-222222222222",
                    status="MEDIA_GENERATION_STATUS_FAILED",
                    error_message="dropped",
                ),
                local_path=None,
                project_id=_PID,
                workflow_id=_WF,
            )
            return VideoResult(
                status=v1.status,
                local_path=dl1,
                project_id=_PID,
                workflow_id=_WF,
                variants=(v1, v2),
            )

    try:
        with DataStore.open(db_path) as store:
            DataRepository(store).upsert_profile("p1", tmp_path / "home" / "profile_p1")
            QueueRepository(store).enqueue_task(
                task_id="edit-atomic-fail",
                profile_name="p1",
                task_type="edit",
                payload={
                    "schema_version": 1,
                    "prompt": "glow",
                    "source_video": str(clip),
                    "project_id": _PID,
                    "count": 2,
                    "output_file": str(out_dir / "edited.mp4"),
                },
            )
        worker = FlowWorker("p1", str(db_path))
        try:
            task = claim_and_release_task(worker.repo, "edit-atomic-fail", "worker:test")
            assert task is not None
            orig_update = worker.repo.update_task_status

            def fail_completed(task_id: str, *, status: str, **kwargs: Any) -> None:
                if status == "completed":
                    raise DataStoreError(detail="disk full", route="queue.update_task_status")
                orig_update(task_id, status=status, **kwargs)

            with (
                patch("gflow_cli.worker.daemon.FlowApiClient", _Client),
                patch.object(worker.repo, "update_task_status", side_effect=fail_completed),
            ):
                await worker.process_task(task)
            done = worker.repo.get_task("edit-atomic-fail")
            assert done is not None
            assert done.status == "failed"
            assert done.checkpoint is not None
            assert done.checkpoint["phase"] == "remote_started"
            reply = common.task_payload("p1", "edit-atomic-fail", db_path)
            assert reply["status"] == "failed"
            assert reply["error"]["charged"] == "maybe"
        finally:
            worker.close()
    finally:
        reset_settings()


def test_codec_task_partial_and_partition_are_conservative_for_unverified_edit_checkpoint(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    staged = tmp_path / "staged.mp4"
    staged.write_bytes(_MP4_BYTES)
    asset = SimpleNamespace(
        flow_media_id="m1",
        local_files=[SimpleNamespace(path=staged)],
    )
    assert codec.partition_output_files([asset], None, requested=3) == ([], [str(staged)])
    assert codec.partition_output_files([asset], {"phase": "remote_started"}, requested=3) == (
        [],
        [str(staged)],
    )

    for cp in (None, {"phase": "remote_started", "media_ids": ["m1"]}):
        task = QueueTask(
            task_id="edit-unverified",
            profile_name="p1",
            task_type="edit",
            status="completed",
            payload={"count": 3},
            checkpoint=cp,
            created_at="2026-12-10T00:00:00Z",
        )
        partial = codec.task_partial(task)
        assert partial["partial"] is True
        assert partial["requested"] == 3
        assert partial["returned"] == 0
        assert partial["charged"] == "maybe"
        assert partial["next_action"] == "reconcile"
        assert partial["retryable"] is False
