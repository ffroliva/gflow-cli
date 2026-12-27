import hashlib
import json
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from gflow_cli.api.dto import AssetInfo, GeneratedImage, ProjectInfo
from gflow_cli.api.image import Aspect, GenerateImageRequest, Model
from gflow_cli.api.video import Aspect as VideoAspect
from gflow_cli.api.video import GenerateVideoRequest, Mode, VideoResult, VideoStarted, VideoStatus
from gflow_cli.config import Settings
from gflow_cli.data.queries import get_prompt_history
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.storage import CloudStorageInfo


def test_record_upload_persists_project_asset_and_file(tmp_path: Path) -> None:
    image_path = tmp_path / "seed.png"
    image_path.write_bytes(b"png-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        project = ProjectInfo(project_id="flow-project-1", title="gflow-cli upload")
        asset = AssetInfo(
            name="media-upload-1",
            project_id="flow-project-1",
            workflow_id="workflow-upload-1",
            display_name="seed.png",
            width=640,
            height=480,
        )
        recorder.record_upload_image(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=project,
            asset=asset,
            image_path=image_path,
        )
        found = recorder.repository.get_asset_by_flow_media_id("default", "media-upload-1")
        assert found is not None
        assert found.flow_project_id == "flow-project-1"
        assert found.local_files[0].path == image_path.resolve()


def test_record_generated_images_persists_generation_metadata(tmp_path: Path) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="redacted")
        project = ProjectInfo(project_id="flow-project-1", title="gflow-cli t2i")
        image = GeneratedImage(
            media_name="media-generated-1",
            workflow_id="workflow-generated-1",
            seed=123,
            prompt="prompt text",
            model_name_type="NARWHAL",
            aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
            fife_url="https://flow-content.google/path?Signature=abc",
            dimensions=(1024, 1792),
            media_generation_id="generation-1",
            display_name="Prompt-paraphrasing private caption",
        )
        req = GenerateImageRequest(
            prompt="prompt text",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=project,
            request=req,
            images=[image],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        asset_row = store.conn.execute(
            "SELECT flow_media_generation_id, metadata_json "
            "FROM assets WHERE flow_media_id='media-generated-1'"
        ).fetchone()
        operation_row = store.conn.execute(
            "SELECT prompt, prompt_hash, prompt_redacted FROM operations WHERE mode='t2i'"
        ).fetchone()
        assert operation_row["prompt"] is None
        assert operation_row["prompt_hash"]
        assert operation_row["prompt_redacted"] == 1
        assert asset_row["flow_media_generation_id"] == "generation-1"
        assert "Signature=abc" not in asset_row["metadata_json"]
        assert "Prompt-paraphrasing private caption" not in asset_row["metadata_json"]
        assert "display_name" not in json.loads(asset_row["metadata_json"])


def test_record_generated_images_persists_transport_when_present(tmp_path: Path) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        project = ProjectInfo(project_id="flow-project-1", title="gflow-cli t2i")
        image = GeneratedImage(
            media_name="media-generated-direct",
            workflow_id="workflow-generated-1",
            seed=123,
            prompt="prompt text",
            model_name_type="NARWHAL",
            aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
            fife_url="https://flow-content.google/path?Signature=abc",
            dimensions=(1024, 1792),
            transport="direct_http",
        )
        req = GenerateImageRequest(
            prompt="prompt text",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=project,
            request=req,
            images=[image],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        asset_row = store.conn.execute(
            "SELECT metadata_json FROM assets WHERE flow_media_id='media-generated-direct'"
        ).fetchone()
        assert asset_row is not None
        metadata = json.loads(asset_row["metadata_json"])
        assert metadata.get("transport") == "direct_http"


def test_record_generated_images_omits_transport_when_none(tmp_path: Path) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        project = ProjectInfo(project_id="flow-project-1", title="gflow-cli t2i")
        image = _generated_image()
        assert image.transport is None
        req = GenerateImageRequest(
            prompt="prompt text",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=project,
            request=req,
            images=[image],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        asset_row = store.conn.execute(
            f"SELECT metadata_json FROM assets WHERE flow_media_id='{image.media_name}'"
        ).fetchone()
        assert asset_row is not None
        metadata = json.loads(asset_row["metadata_json"])
        assert "transport" not in metadata


def _generated_image() -> GeneratedImage:
    return GeneratedImage(
        media_name="media-generated-1",
        workflow_id="workflow-generated-1",
        seed=123,
        prompt="expanded prompt",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url="https://flow-content.google/path?Signature=abc",
        dimensions=(1024, 1792),
        media_generation_id="generation-1",
        display_name="Flow searchable caption",
    )


_PATH_KEYS = {"transport", "route", "visibility", "retried"}


def test_direct_submit_recorded_like_ui_plus_route_visibility_retried(tmp_path: Path) -> None:
    """Row 28: a direct submit writes the rows a UI submit writes, plus the path it took;
    prompt redaction still applies."""
    from dataclasses import replace

    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    req = GenerateImageRequest(prompt="prompt text", aspect=Aspect.PORTRAIT, model=Model.NARWHAL)
    ui_image = _generated_image()
    direct_image = replace(
        ui_image,
        media_name="media-direct-1",
        transport="direct_http",
        visibility="headless",
        retried=True,
    )
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="redacted")
        project = ProjectInfo(project_id="flow-project-1", title="gflow-cli t2i")
        for image in (ui_image, direct_image):
            recorder.record_generated_images(
                profile_name="default",
                profile_dir=tmp_path / "profile_default",
                project=project,
                request=req,
                images=[image],
                saved_paths=[saved],
                input_media_ids=[],
                operation_kind="t2i",
            )
        ops = store.conn.execute(
            "SELECT command, mode, status, prompt, prompt_hash, prompt_redacted, model "
            "FROM operations ORDER BY rowid"
        ).fetchall()
        assert len(ops) == 2
        assert dict(ops[0]) == dict(ops[1])
        assert ops[1]["prompt"] is None
        assert ops[1]["prompt_redacted"] == 1

        def meta(media: str) -> dict[str, object]:
            row = store.conn.execute(
                "SELECT metadata_json FROM assets WHERE flow_media_id = ?", (media,)
            ).fetchone()
            return json.loads(row["metadata_json"])

        ui_meta, direct_meta = meta(ui_image.media_name), meta("media-direct-1")
        assert set(direct_meta) == set(ui_meta) | _PATH_KEYS
        assert {k: direct_meta[k] for k in _PATH_KEYS} == {
            "transport": "direct_http",
            "route": "direct",
            "visibility": "headless",
            "retried": True,
        }
        assert "prompt text" not in json.dumps(direct_meta)

        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=tmp_path / "profile_default",
            request=GenerateVideoRequest(prompt="video prompt", mode=Mode.T2V),
            result=VideoResult(
                status=VideoStatus(
                    media_id="media-video-direct", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"
                ),
                local_path=None,
                project_id="flow-project-1",
                transport="direct_http",
                visibility="headless",
                retried=False,
            ),
        )
        video_meta = meta("media-video-direct")
        assert {k: video_meta[k] for k in _PATH_KEYS} == {
            "transport": "direct_http",
            "route": "direct",
            "visibility": "headless",
            "retried": False,
        }


def test_record_generated_images_persists_original_and_expanded_prompt(tmp_path: Path) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        project = ProjectInfo(project_id="flow-project-1", title="gflow-cli t2i")
        # The request carries the EXPANDED prompt (what was submitted to Flow)
        # AND the user's original prompt (recorder reads both off the request).
        req = GenerateImageRequest(
            prompt="a richly detailed expanded prompt",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
            original_prompt="cat in space",
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=project,
            request=req,
            images=[_generated_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        row = store.conn.execute(
            "SELECT prompt, expanded_prompt, prompt_redacted FROM operations WHERE mode='t2i'"
        ).fetchone()
        # Original is the recorded prompt; expansion is preserved separately.
        assert row["prompt"] == "cat in space"
        assert row["expanded_prompt"] == "a richly detailed expanded prompt"
        assert row["prompt_redacted"] == 0
        asset_metadata = store.conn.execute(
            "SELECT metadata_json FROM assets WHERE flow_media_id='media-generated-1'"
        ).fetchone()
        assert json.loads(asset_metadata["metadata_json"])["display_name"] == (
            "Flow searchable caption"
        )


def test_expanded_prompt_withheld_when_history_redacted(tmp_path: Path) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="redacted")
        project = ProjectInfo(project_id="flow-project-1", title="gflow-cli t2i")
        req = GenerateImageRequest(
            prompt="a richly detailed expanded prompt",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
            original_prompt="cat in space",
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=project,
            request=req,
            images=[_generated_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        row = store.conn.execute(
            "SELECT prompt, prompt_hash, expanded_prompt, prompt_redacted "
            "FROM operations WHERE mode='t2i'"
        ).fetchone()
        # Redacted mode withholds BOTH prompt texts; only the original's hash survives.
        assert row["prompt"] is None
        assert row["prompt_hash"]
        assert row["expanded_prompt"] is None
        assert row["prompt_redacted"] == 1


def test_no_expansion_leaves_expanded_prompt_null(tmp_path: Path) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        project = ProjectInfo(project_id="flow-project-1", title="gflow-cli t2i")
        req = GenerateImageRequest(
            prompt="cat in space",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=project,
            request=req,
            images=[_generated_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        row = store.conn.execute(
            "SELECT prompt, expanded_prompt FROM operations WHERE mode='t2i'"
        ).fetchone()
        assert row["prompt"] == "cat in space"
        assert row["expanded_prompt"] is None


def test_record_started_video_persists_expanded_prompt(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        request = GenerateVideoRequest(
            prompt="a cinematic expanded video prompt",
            mode=Mode.T2V,
            aspect=VideoAspect.PORTRAIT,
            original_prompt="a dog surfing",
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=request,
            started=VideoStarted(
                media_id="media-video-1",
                project_id="flow-project-video-1",
                flow_operation_id="operation-video-1",
            ),
        )
        row = store.conn.execute(
            "SELECT prompt, expanded_prompt FROM operations WHERE mode='t2v'"
        ).fetchone()
        assert row["prompt"] == "a dog surfing"
        assert row["expanded_prompt"] == "a cinematic expanded video prompt"


def test_record_started_video_persists_pending_media_and_operation(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        request = GenerateVideoRequest(
            prompt="video prompt",
            mode=Mode.T2V,
            aspect=VideoAspect.PORTRAIT,
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=request,
            started=VideoStarted(
                media_id="media-video-1",
                project_id="flow-project-video-1",
                flow_operation_id="operation-video-1",
            ),
        )
        asset = recorder.repository.get_asset_by_flow_media_id("default", "media-video-1")
        assert asset is not None
        row = store.conn.execute(
            "SELECT status, flow_operation_id FROM operations WHERE mode='t2v'"
        ).fetchone()
        assert row["status"] == "started"
        assert row["flow_operation_id"] == "operation-video-1"


def test_record_failed_delivery_error_settles_proven_completed_asset(tmp_path: Path) -> None:
    from gflow_cli import paths
    from gflow_cli.api.video import VideoResult, VideoStatus
    from gflow_cli.data.models import OperationKind
    from gflow_cli.errors import ConfigurationError

    saved = tmp_path / "video.mp4"
    saved.write_bytes(b"mp4")
    directory = tmp_path / "out.mp4"
    directory.mkdir()

    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        request = GenerateVideoRequest(
            prompt="video prompt", mode=Mode.T2V, aspect=VideoAspect.PORTRAIT
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=request,
            started=VideoStarted(media_id="media-delivery", project_id="flow-project"),
        )
        item = VideoResult(
            status=VideoStatus(
                media_id="media-delivery", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"
            ),
            local_path=saved,
        )
        with pytest.raises(ConfigurationError) as raised:
            paths.relocate_video(item, directory)
        error = raised.value

        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            command="video t2v",
            mode=OperationKind.T2V,
            request=request,
            flow_project_id="flow-project",
            flow_media_ids=["media-delivery"],
            exc=error,
        )

        asset = recorder.repository.get_asset_by_flow_media_id("default", "media-delivery")
        assert asset is not None
        assert asset.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        operation = store.conn.execute("SELECT status FROM operations").fetchone()
        assert operation["status"] == "failed"


def test_record_failed_accepted_only_ids_leave_the_asset_pending(tmp_path: Path) -> None:
    """Accepted is not completed (#1948): only a clip already on disk may be settled."""
    from gflow_cli.data.models import OperationKind
    from gflow_cli.errors import GFlowError

    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        request = GenerateVideoRequest(
            prompt="video prompt", mode=Mode.T2V, aspect=VideoAspect.PORTRAIT
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=request,
            started=VideoStarted(media_id="media-accepted", project_id="flow-project"),
        )
        error = GFlowError(detail="accepted, then collection failed", charged="maybe")
        error.completed_media_ids = ["media-accepted"]

        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            command="video t2v",
            mode=OperationKind.T2V,
            request=request,
            flow_project_id="flow-project",
            flow_media_ids=["media-accepted"],
            exc=error,
        )

        asset = recorder.repository.get_asset_by_flow_media_id("default", "media-accepted")
        assert asset is not None
        assert asset.status != "MEDIA_GENERATION_STATUS_SUCCESSFUL"


def test_record_completed_video_stores_empty_ids_as_null_on_a_new_asset(tmp_path: Path) -> None:
    """No row from submit time: an empty project / workflow id is stored as NULL, not ""."""
    saved = tmp_path / "video.mp4"
    saved.write_bytes(b"video-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        recorder.repository.upsert_profile("default", tmp_path / "profile_default")
        request = GenerateVideoRequest(
            prompt="video prompt", mode=Mode.T2V, aspect=VideoAspect.PORTRAIT
        )
        result = VideoResult(
            status=VideoStatus(
                media_id="media-video-empty-ids",
                status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
            ),
            local_path=saved,
            project_id="",
            workflow_id="",
        )
        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=tmp_path / "profile_default",
            request=request,
            result=result,
        )
        row = store.conn.execute(
            "SELECT flow_project_id, flow_workflow_id FROM assets WHERE flow_media_id = ?",
            ("media-video-empty-ids",),
        ).fetchone()
        assert row["flow_project_id"] is None
        assert row["flow_workflow_id"] is None


def test_record_completed_video_updates_media_operation_and_file(tmp_path: Path) -> None:
    saved = tmp_path / "video.mp4"
    saved.write_bytes(b"video-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        request = GenerateVideoRequest(
            prompt="video prompt",
            mode=Mode.T2V,
            aspect=VideoAspect.PORTRAIT,
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=request,
            started=VideoStarted(
                media_id="media-video-1",
                project_id="flow-project-video-1",
                flow_operation_id="media-video-1",
            ),
        )
        result = VideoResult(
            status=VideoStatus(
                media_id="media-video-1",
                status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
            ),
            local_path=saved,
            project_id="flow-project-video-1",
            flow_operation_id="media-video-1",
        )
        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=tmp_path / "profile_default",
            request=request,
            result=result,
        )
        asset = recorder.repository.get_asset_by_flow_media_id("default", "media-video-1")
        assert asset is not None
        assert asset.flow_project_id == "flow-project-video-1"
        assert asset.local_files[0].path == saved.resolve()
        row = store.conn.execute(
            "SELECT status, completed_at FROM operations WHERE mode='t2v'"
        ).fetchone()
        assert row["status"] == "succeeded"
        assert row["completed_at"] is not None


def test_record_completed_video_with_cloud_storage_uses_cloud_columns(
    tmp_path: Path,
) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        request = GenerateVideoRequest(
            prompt="video prompt",
            mode=Mode.T2V,
            aspect=VideoAspect.PORTRAIT,
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=request,
            started=VideoStarted(
                media_id="media-video-1",
                project_id="flow-project-video-1",
                flow_operation_id="media-video-1",
            ),
        )
        result = VideoResult(
            status=VideoStatus(
                media_id="media-video-1",
                status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
            ),
            local_path=tmp_path / "cloud-placeholder.mp4",
            project_id="flow-project-video-1",
            flow_operation_id="media-video-1",
        )
        cloud_info = CloudStorageInfo(
            uri="s3://bucket/prefix/videos/2026-05-28/media-video-1.mp4",
            provider="s3",
        )

        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=tmp_path / "profile_default",
            request=request,
            result=result,
            cloud_storage_info=cloud_info,
        )

        row = store.conn.execute(
            "SELECT path, bytes, sha256, storage_provider, cloud_uri FROM local_files"
        ).fetchone()
        # The v1 schema keeps local_files.path NOT NULL for the unique key, so
        # cloud rows store the URI there while hydrated records expose path=None.
        assert row["path"] == cloud_info.uri
        assert row["bytes"] is None
        assert row["sha256"] is None
        assert row["storage_provider"] == "s3"
        assert row["cloud_uri"] == cloud_info.uri
        asset = recorder.repository.get_asset_by_flow_media_id("default", "media-video-1")
        assert asset is not None
        assert asset.local_files[0].path is None
        assert asset.local_files[0].cloud_uri == cloud_info.uri


# ---------------------------------------------------------------------------
# metadata_json.tool — applied-tool provenance (PR2 §8)
# ---------------------------------------------------------------------------


def _applied_tool() -> object:
    from gflow_cli.tools.invocation import AppliedTool

    return AppliedTool(
        name="creative-director",
        version="1",
        model="gemini-2.5-flash",
        config_hash="a" * 64,
        params=(("style", "cinema"),),
    )


def _op_tool_meta(store: DataStore, mode: str) -> dict[str, object]:
    row = store.conn.execute(
        "SELECT metadata_json FROM operations WHERE mode = ?", (mode,)
    ).fetchone()
    assert row["metadata_json"]
    return json.loads(row["metadata_json"])["tool"]


def test_record_generated_images_persists_tool_metadata_store_mode(tmp_path: Path) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = GenerateImageRequest(
            prompt="a richly detailed expanded prompt",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
            original_prompt="cat",
            tool=_applied_tool(),  # type: ignore[arg-type]
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=ProjectInfo(project_id="p1", title="t"),
            request=req,
            images=[_generated_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        tool = _op_tool_meta(store, "t2i")
        assert tool["name"] == "creative-director"
        assert tool["version"] == "1"
        assert tool["model"] == "gemini-2.5-flash"
        assert tool["params"] == {"style": "cinema"}
        assert tool["config_hash"] == "a" * 64
        # Store mode does NOT carry a params_hash (the raw params are stored).
        assert "params_hash" not in tool


def test_record_generated_images_redacts_tool_metadata(tmp_path: Path) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="redacted")
        req = GenerateImageRequest(
            prompt="expanded",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
            original_prompt="cat",
            tool=_applied_tool(),  # type: ignore[arg-type]
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=ProjectInfo(project_id="p1", title="t"),
            request=req,
            images=[_generated_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        tool = _op_tool_meta(store, "t2i")
        # Redacted mode stores only name/version/params_hash/config_hash — never
        # the raw model or free-text params (redact_metadata wouldn't catch them).
        assert tool == {
            "name": "creative-director",
            "version": "1",
            "params_hash": hashlib.sha256(
                json.dumps({"style": "cinema"}, sort_keys=True).encode("utf-8")
            ).hexdigest(),
            "config_hash": "a" * 64,
        }
        assert "model" not in tool
        assert "params" not in tool


def test_record_generated_images_without_tool_writes_no_tool_metadata(tmp_path: Path) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = GenerateImageRequest(prompt="cat", aspect=Aspect.PORTRAIT, model=Model.NARWHAL)
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=ProjectInfo(project_id="p1", title="t"),
            request=req,
            images=[_generated_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        row = store.conn.execute("SELECT metadata_json FROM operations WHERE mode='t2i'").fetchone()
        # No tool applied → metadata_json carries no tool key (NULL or no 'tool').
        meta = json.loads(row["metadata_json"]) if row["metadata_json"] else {}
        assert "tool" not in meta


# ---------------------------------------------------------------------------
# metadata_json entity provenance — which character entity produced this? (#402)
# ---------------------------------------------------------------------------


def _op_meta(store: DataStore, mode: str) -> dict[str, object]:
    row = store.conn.execute(
        "SELECT metadata_json FROM operations WHERE mode = ?", (mode,)
    ).fetchone()
    return json.loads(row["metadata_json"]) if row["metadata_json"] else {}


def test_record_generated_images_persists_entity_provenance(tmp_path: Path) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = GenerateImageRequest(
            prompt="the same character, on a beach",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
            reference_entities=("entity-abc", "entity-def"),
            reference_entity_names=("Ana", "Bruno"),
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=ProjectInfo(project_id="p1", title="t"),
            request=req,
            images=[_generated_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="i2i",
        )
        meta = _op_meta(store, "i2i")
        # Send order is provenance: entity_ids[0] is the first attached entity.
        assert meta["entity_ids"] == ["entity-abc", "entity-def"]
        assert meta["entity_names"] == ["Ana", "Bruno"]


def test_record_generated_images_entity_provenance_does_not_clobber_tool(tmp_path: Path) -> None:
    """``set_operation_metadata`` overwrites the whole column, so entity and tool
    provenance must be composed into a single write — not two sequential ones."""
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = GenerateImageRequest(
            prompt="expanded",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
            original_prompt="cat",
            tool=_applied_tool(),  # type: ignore[arg-type]
            reference_entities=("entity-abc",),
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=ProjectInfo(project_id="p1", title="t"),
            request=req,
            images=[_generated_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="i2i",
        )
        meta = _op_meta(store, "i2i")
        assert meta["entity_ids"] == ["entity-abc"]
        assert isinstance(meta["tool"], dict)
        assert meta["tool"]["name"] == "creative-director"


def test_record_generated_images_without_entities_writes_no_entity_metadata(
    tmp_path: Path,
) -> None:
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        req = GenerateImageRequest(prompt="cat", aspect=Aspect.PORTRAIT, model=Model.NARWHAL)
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=ProjectInfo(project_id="p1", title="t"),
            request=req,
            images=[_generated_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        meta = _op_meta(store, "t2i")
        assert "entity_ids" not in meta
        assert "entity_names" not in meta


def test_record_generated_images_keeps_entity_ids_but_not_names_in_redacted_mode(
    tmp_path: Path,
) -> None:
    """Entity ids are opaque Flow handles and stay; a name can come from the prompt
    (``@Name``), so redacted mode does not store it (#1661)."""
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="redacted")
        req = GenerateImageRequest(
            prompt="a beach",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
            reference_entities=("entity-abc",),
            reference_entity_names=("Ana",),
        )
        recorder.record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=ProjectInfo(project_id="p1", title="t"),
            request=req,
            images=[_generated_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="i2i",
        )
        meta = _op_meta(store, "i2i")
        assert meta["entity_ids"] == ["entity-abc"]
        assert "entity_names" not in meta


def test_record_started_video_persists_entity_provenance(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        request = GenerateVideoRequest(
            prompt="the same character, walking",
            mode=Mode.R2V,
            aspect=VideoAspect.PORTRAIT,
            reference_entities=("entity-abc",),
            reference_entity_names=("Ana",),
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=request,
            started=VideoStarted(
                media_id="media-video-1",
                project_id="flow-project-video-1",
                flow_operation_id="operation-video-1",
            ),
        )
        meta = _op_meta(store, "r2v")
        assert meta["entity_ids"] == ["entity-abc"]
        assert meta["entity_names"] == ["Ana"]


def test_record_started_video_without_entities_writes_no_entity_metadata(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        request = GenerateVideoRequest(
            prompt="a dog surfing",
            mode=Mode.T2V,
            aspect=VideoAspect.PORTRAIT,
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=request,
            started=VideoStarted(
                media_id="media-video-1",
                project_id="flow-project-video-1",
                flow_operation_id="operation-video-1",
            ),
        )
        meta = _op_meta(store, "t2v")
        assert "entity_ids" not in meta
        assert "entity_names" not in meta


class TestIsMediaRecorded:
    """Recorder-level half of the #281 pre-download attribution guard.

    ``is_media_recorded`` is the boolean wrapper the CLI layer calls BEFORE
    downloading anything (``recorder.verify_media_attribution``, called from
    ``cli_image._run_t2i`` / ``_run_i2i``) — see ``tests/cli/test_cli_image.py``.
    """

    def test_false_when_nothing_recorded(self, tmp_path: Path) -> None:
        with DataStore.open(tmp_path / "gflow.db") as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            assert (
                recorder.is_media_recorded(profile_name="default", flow_media_id="media-x") is False
            )

    def test_true_after_generated_image_recorded(self, tmp_path: Path) -> None:
        saved = tmp_path / "image.png"
        saved.write_bytes(b"image-bytes")
        with DataStore.open(tmp_path / "gflow.db") as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            project = ProjectInfo(project_id="flow-project-1", title="gflow-cli t2i")
            req = GenerateImageRequest(
                prompt="prompt text", aspect=Aspect.PORTRAIT, model=Model.NARWHAL
            )
            recorder.record_generated_images(
                profile_name="default",
                profile_dir=tmp_path / "profile_default",
                project=project,
                request=req,
                images=[_generated_image()],
                saved_paths=[saved],
                input_media_ids=[],
                operation_kind="t2i",
            )
            assert (
                recorder.is_media_recorded(
                    profile_name="default", flow_media_id="media-generated-1"
                )
                is True
            )

    def test_is_scoped_to_profile(self, tmp_path: Path) -> None:
        """Same flow_media_id recorded under a different profile must not count."""
        saved = tmp_path / "image.png"
        saved.write_bytes(b"image-bytes")
        with DataStore.open(tmp_path / "gflow.db") as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            project = ProjectInfo(project_id="flow-project-1", title="gflow-cli t2i")
            req = GenerateImageRequest(
                prompt="prompt text", aspect=Aspect.PORTRAIT, model=Model.NARWHAL
            )
            recorder.record_generated_images(
                profile_name="default",
                profile_dir=tmp_path / "profile_default",
                project=project,
                request=req,
                images=[_generated_image()],
                saved_paths=[saved],
                input_media_ids=[],
                operation_kind="t2i",
            )
            assert (
                recorder.is_media_recorded(
                    profile_name="other-profile", flow_media_id="media-generated-1"
                )
                is False
            )


def _generated_image_named(media_name: str) -> GeneratedImage:
    return GeneratedImage(
        media_name=media_name,
        workflow_id=f"workflow-{media_name}",
        seed=123,
        prompt="expanded prompt",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url="https://flow-content.google/path?Signature=abc",
        dimensions=(1024, 1792),
        media_generation_id=f"generation-{media_name}",
    )


class TestVerifyMediaAttribution:
    """Behavior suite for ``OperationRecorder.verify_media_attribution`` — the
    #281 pre-download attribution guard, consolidated onto the recorder from
    three near-identical module-level copies (issue #283). CLI-level wiring
    coverage (the guard actually fires before download in each generation
    flow, exit code 26) lives in ``tests/cli/test_cli_image.py``.
    """

    def test_passes_when_no_media_recorded(self, tmp_path: Path) -> None:
        with DataStore.open(tmp_path / "gflow.db") as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            images = [_generated_image_named("m1"), _generated_image_named("m2")]

            recorder.verify_media_attribution(profile_name="default", images=images)  # no raise

    def test_raises_listing_only_already_recorded_uuids(self, tmp_path: Path) -> None:
        from gflow_cli.errors import MediaAttributionError

        saved = tmp_path / "image.png"
        saved.write_bytes(b"image-bytes")
        with DataStore.open(tmp_path / "gflow.db") as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            project = ProjectInfo(project_id="flow-project-1", title="gflow-cli t2i")
            req = GenerateImageRequest(
                prompt="prompt text", aspect=Aspect.PORTRAIT, model=Model.NARWHAL
            )
            # Record "m2" so the guard sees it as already-recorded local history.
            recorder.record_generated_images(
                profile_name="default",
                profile_dir=tmp_path / "profile_default",
                project=project,
                request=req,
                images=[_generated_image_named("m2")],
                saved_paths=[saved],
                input_media_ids=[],
                operation_kind="t2i",
            )

            images = [
                _generated_image_named("m1"),
                _generated_image_named("m2"),
                _generated_image_named("m3"),
            ]

            with pytest.raises(MediaAttributionError) as exc_info:
                recorder.verify_media_attribution(profile_name="default", images=images)

            message = str(exc_info.value)
            assert "m2" in message
            assert "m1" not in message
            assert "m3" not in message

    def test_raises_when_same_media_name_appears_twice_in_one_batch(self, tmp_path: Path) -> None:
        """Intra-batch duplicate check: the classic transport can return the
        same ``media_name`` more than once for a single batch submission (the
        agentic transport's own DOM-scrape ambiguity check in ``await_images``
        already rules this out upstream). Two "different" images sharing one
        ``flow_media_id`` must not both be silently attributed to one asset
        row — this must raise even with an EMPTY local history (no DB lookup
        needed to detect it)."""
        from gflow_cli.errors import MediaAttributionError

        with DataStore.open(tmp_path / "gflow.db") as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            images = [
                _generated_image_named("m1"),
                _generated_image_named("m2"),
                _generated_image_named("m1"),
            ]

            with pytest.raises(MediaAttributionError) as exc_info:
                recorder.verify_media_attribution(profile_name="default", images=images)

            message = str(exc_info.value)
            assert "m1" in message

    def test_no_duplicate_when_every_media_name_is_distinct(self, tmp_path: Path) -> None:
        """Regression guard: distinct media_names in one batch must not trip
        the intra-batch duplicate check."""
        with DataStore.open(tmp_path / "gflow.db") as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            images = [_generated_image_named("m1"), _generated_image_named("m2")]

            recorder.verify_media_attribution(profile_name="default", images=images)  # no raise


class TestEscalateAssetCollision:
    """``escalate_asset_collision`` (issue #281/#282 review) consolidates
    three near-identical ``except DataIntegrityError`` blocks previously
    duplicated across ``cli_image.py``, ``image_batch.py``, and
    ``worker/daemon.py``. It must escalate ONLY the asset-collision route
    (``data.upsert_asset`` — the ``UNIQUE(profile_name, flow_media_id)``
    constraint) to ``MediaAttributionError``; any other ``DataIntegrityError``
    route (e.g. a bare ``insert_operation`` / ``link_operation_asset`` write
    failure) is unrelated to media attribution and must return normally so
    the caller's generic ``DataStoreError`` warn-and-continue path handles it.
    """

    def test_upsert_asset_route_escalates_to_media_attribution_error(self) -> None:
        from gflow_cli.data.recorder import escalate_asset_collision
        from gflow_cli.errors import DataIntegrityError, MediaAttributionError

        exc = DataIntegrityError(
            detail="UNIQUE constraint failed: assets.profile_name, assets.flow_media_id",
            route="data.upsert_asset",
        )
        images = [_generated_image_named("m1")]
        saved_paths = [Path("out/m1_1.png")]

        with pytest.raises(MediaAttributionError) as exc_info:
            escalate_asset_collision(exc, images=images, saved_paths=saved_paths)

        assert exc_info.value.__cause__ is exc
        assert "m1" in str(exc_info.value)

    def test_unrelated_route_returns_normally_without_raising(self) -> None:
        """route='data.link_operation_asset' is an unrelated write failure —
        must NOT be mislabeled as a media collision, and must NOT raise at
        all (the caller falls through to its own warn-and-continue path)."""
        from gflow_cli.data.recorder import escalate_asset_collision
        from gflow_cli.errors import DataIntegrityError

        exc = DataIntegrityError(detail="FK failure", route="data.link_operation_asset")
        images = [_generated_image_named("m1")]
        saved_paths = [Path("out/m1_1.png")]

        escalate_asset_collision(exc, images=images, saved_paths=saved_paths)  # no raise

    def test_message_names_all_candidates_not_just_index_zero(self) -> None:
        """Honesty over false precision: the colliding index is unrecoverable
        from sqlite's bare UNIQUE-violation error, so the message must name
        every candidate flow_media_id / saved path ("one of ..."), not just
        images[0] / saved_paths[0], and must note that earlier images in the
        batch/operation may already be recorded."""
        from gflow_cli.data.recorder import escalate_asset_collision
        from gflow_cli.errors import DataIntegrityError, MediaAttributionError

        exc = DataIntegrityError(detail="UNIQUE constraint failed", route="data.upsert_asset")
        images = [_generated_image_named("m1"), _generated_image_named("m2")]
        saved_paths = [Path("out/m1_1.png"), Path("out/m2_1.png")]

        with pytest.raises(MediaAttributionError) as exc_info:
            escalate_asset_collision(exc, images=images, saved_paths=saved_paths)

        message = str(exc_info.value)
        assert "m1" in message
        assert "m2" in message
        assert "m1_1.png" in message
        assert "m2_1.png" in message
        assert "may already" in message


def test_record_started_video_persists_tool_metadata(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        request = GenerateVideoRequest(
            prompt="expanded video prompt",
            mode=Mode.T2V,
            aspect=VideoAspect.PORTRAIT,
            original_prompt="a dog",
            tool=_applied_tool(),  # type: ignore[arg-type]
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=request,
            started=VideoStarted(media_id="m1", project_id="pv1", flow_operation_id="o1"),
        )
        tool = _op_tool_meta(store, "t2v")
        assert tool["name"] == "creative-director"
        assert tool["model"] == "gemini-2.5-flash"
        assert tool["params"] == {"style": "cinema"}


# ---------------------------------------------------------------------------
# Store ownership (Task B2): a recorder built from an INJECTED repository
# must never close the caller's store; only OperationRecorder.open() (which
# creates its own store) may close it.
# ---------------------------------------------------------------------------


def test_injected_repository_is_not_closed(tmp_path: Path) -> None:
    store = DataStore.open(tmp_path / "db.sqlite")
    recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
    recorder.close()
    store.conn.execute("SELECT 1")  # still usable — recorder did not close it
    store.close()


def test_factory_owned_store_is_closed(tmp_path: Path) -> None:
    recorder = OperationRecorder.open(Settings(home=tmp_path))
    owned = recorder.repository.store
    recorder.close()
    with pytest.raises(sqlite3.ProgrammingError):
        owned.conn.execute("SELECT 1")


def test_record_started_extend_persists_a_pending_video(tmp_path: Path) -> None:
    """An extend segment is billed the moment Flow accepts it, so it must land
    in the catalog before the ~2 min poll — otherwise an interrupted run leaves
    paid media invisible to `gflow data`. `data sync` cannot rescue it: sync
    reconciles rows that already exist, it does not create them."""
    from gflow_cli.api.video_extend import ExtendStarted

    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        recorder.record_started_extend(
            profile_name="p",
            profile_dir=tmp_path,
            project_id="7d3d6bd9-a39f-4c2d-b772-146e73e539cf",
            aspect="16:9",
            started=ExtendStarted(
                media_id="37930141-ee54-4fe2-9f60-9eb959ca11ff",
                workflow_id="c83c6aa6-be52-4b67-8eed-dd753f381854",
                model_key="veo_3_1_extension_lite",
                unit_cost=10,
            ),
        )
        row = store.conn.execute("SELECT flow_media_id, status, model FROM assets").fetchone()
    assert row is not None
    assert row[0] == "37930141-ee54-4fe2-9f60-9eb959ca11ff"
    assert row[1] == "pending"
    assert row[2] == "veo_3_1_extension_lite"


_EXT_MEDIA = "a69e0c3b-47a2-4751-81e9-c8d923832aa0"
_EXT_PROJECT = "5dffb6db-83dc-43a2-bed9-613b0661a35b"


def _catalog_with_source(store: DataStore, tmp_path: Path) -> DataRepository:
    """A catalog holding one finished source clip (workflow ``src-wf``)."""
    from gflow_cli.data.models import AssetKind, AssetRecord, ProjectRecord

    repo = DataRepository(store)
    repo.upsert_profile("p", tmp_path)
    repo.upsert_project(
        ProjectRecord(
            id="pr", profile_name="p", flow_project_id=_EXT_PROJECT, title="t", source="generated"
        )
    )
    repo.upsert_asset(
        AssetRecord(
            id="src",
            profile_name="p",
            flow_project_id=_EXT_PROJECT,
            flow_media_id=_EXT_MEDIA,
            flow_workflow_id="src-wf",
            flow_media_generation_id=None,
            kind=AssetKind.VIDEO,
            status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
            model="veo_3_1_lite",
            aspect_ratio="portrait",
            width=None,
            height=None,
            duration_seconds=8.0,
            seed=None,
            metadata_json={"display_name": "cup"},
        )
    )
    return repo


def _start_extend(repo: DataRepository, tmp_path: Path, *, media: str, source: str) -> None:
    from gflow_cli.api.video_extend import ExtendStarted

    OperationRecorder(repo, prompt_mode="store").record_started_extend(
        profile_name="p",
        profile_dir=tmp_path,
        project_id=_EXT_PROJECT,
        aspect="9:16",
        source_media_id=source,
        # A workflow id other than the source's: _started_handler refuses an equal one.
        started=ExtendStarted(media_id=media, workflow_id="new-wf", model_key="omni_extend_4s"),
    )


def _asset_rows(store: DataStore) -> list[tuple[object, ...]]:
    return store.conn.execute(
        "SELECT id, status, model, metadata_json, duration_seconds, flow_workflow_id FROM assets"
    ).fetchall()


def test_an_in_place_extend_writes_nothing_at_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1184: an extend that grows the SOURCE id in place may still fail or time out, so
    the submit-time hook must leave the clip's row as it was. It needs no catalog read to
    decide that, so a broken catalog cannot abort a run Flow already billed."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = _catalog_with_source(store, tmp_path)
        before = _asset_rows(store)

        def _broken(*_a: object, **_k: object) -> None:
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(repo, "get_asset_by_flow_media_id", _broken)
        _start_extend(repo, tmp_path, media=_EXT_MEDIA, source=_EXT_MEDIA)
        assert _asset_rows(store) == before


def test_an_in_place_extend_of_an_uncatalogued_clip_leaves_no_row(tmp_path: Path) -> None:
    """A source made in Flow's UI or on another machine is not in the catalog. Its in-place
    extend must not leave a ``pending`` row for the source id that nothing ever settles."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        _start_extend(repo, tmp_path, media=_EXT_MEDIA, source=_EXT_MEDIA)
        OperationRecorder(repo, prompt_mode="store").record_extended_in_place(
            profile_name="p", media_id=_EXT_MEDIA, workflow_id="new-wf", model_key="k"
        )
        assert _asset_rows(store) == []


def test_a_recorded_id_that_is_not_the_source_still_fails_loudly(tmp_path: Path) -> None:
    """Only the SOURCE id grows in place. Any other already-recorded id is a collision the
    caller surfaces as ``extend_record_failed``; it must never rewrite that other row."""
    from gflow_cli.errors import DataIntegrityError

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = _catalog_with_source(store, tmp_path)
        before = _asset_rows(store)
        with pytest.raises(DataIntegrityError):
            _start_extend(repo, tmp_path, media=_EXT_MEDIA, source="some-other-source")
        assert _asset_rows(store) == before


def test_an_in_place_extend_notes_the_source_row_after_success(tmp_path: Path) -> None:
    """After Flow reports success the row carries the billed generation's workflow id and
    when it grew; its id, status, model and source workflow stay the clip's own."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = _catalog_with_source(store, tmp_path)
        OperationRecorder(repo, prompt_mode="store").record_extended_in_place(
            profile_name="p",
            media_id=_EXT_MEDIA,
            workflow_id="new-wf",
            model_key="macaron_cookie_extend_4s",
        )
        rows = _asset_rows(store)
    assert len(rows) == 1
    row_id, status, model, meta_text, duration, workflow = rows[0]
    assert (row_id, status, model, workflow) == (
        "src",
        "MEDIA_GENERATION_STATUS_SUCCESSFUL",
        "veo_3_1_lite",
        "src-wf",
    )
    assert duration is None  # the clip grew, so the stored 8 s is no longer true
    meta = json.loads(str(meta_text))
    assert meta["display_name"] == "cup"
    assert meta["extended_by"] == "macaron_cookie_extend_4s"
    assert meta["extend_workflow_id"] == "new-wf"
    assert meta["extended_at"]
    assert "extend_unit_cost" not in meta  # flow.google.com reports no price


def test_record_started_extend_does_not_persist_the_prompt(tmp_path: Path) -> None:
    """A user who set history_prompts=redacted asked for prompts NOT to be
    stored. Asset metadata is not where prompts live on any other path either —
    every sibling write is redact_metadata(...) or {} — so the extend row keeps
    the cost and nothing else."""
    from gflow_cli.api.video_extend import ExtendStarted

    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="redacted")
        recorder.record_started_extend(
            profile_name="p",
            profile_dir=tmp_path,
            project_id="7d3d6bd9-a39f-4c2d-b772-146e73e539cf",
            aspect="16:9",
            started=ExtendStarted(
                media_id="37930141-ee54-4fe2-9f60-9eb959ca11ff",
                workflow_id="wf",
                model_key="veo_3_1_extension_lite",
                unit_cost=10,
            ),
        )
        raw = store.conn.execute("SELECT metadata_json FROM assets").fetchone()[0]
    assert "prompt" not in (raw or "")


def _started(media: str = "media-v", workflow: str | None = "wf-v") -> VideoStarted:
    return VideoStarted(
        media_id=media, project_id="proj-v", flow_operation_id="op-v", workflow_id=workflow
    )


def _t2v() -> GenerateVideoRequest:
    return GenerateVideoRequest(prompt="p", mode=Mode.T2V, aspect=VideoAspect.PORTRAIT)


def test_started_video_records_the_workflow_id_on_the_asset(tmp_path: Path) -> None:
    """#898 item 2: it was hardcoded None, so a video could not be found by workflow id."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        recorder.record_started_video(
            profile_name="default", profile_dir=tmp_path / "pd", request=_t2v(), started=_started()
        )
        asset = recorder.repository.get_asset_by_flow_media_id("default", "media-v")
        assert asset is not None and asset.flow_workflow_id == "wf-v"
        by_wf = recorder.repository.get_asset_by_any_id("default", "wf-v")
        assert by_wf is not None and by_wf.flow_media_id == "media-v"


def test_completed_video_keeps_the_workflow_id_the_start_recorded(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        recorder.record_started_video(
            profile_name="default", profile_dir=tmp_path / "pd", request=_t2v(), started=_started()
        )
        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=tmp_path / "pd",
            request=_t2v(),
            result=VideoResult(
                status=VideoStatus(media_id="media-v", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=None,
                project_id="proj-v",
            ),
        )
        asset = recorder.repository.get_asset_by_flow_media_id("default", "media-v")
        assert asset is not None and asset.flow_workflow_id == "wf-v"


def test_completed_video_records_the_workflow_id_it_carries(tmp_path: Path) -> None:
    """A start that named no workflow id (the labs reply) is filled in by the result."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "pd",
            request=_t2v(),
            started=_started(media="media-w", workflow=None),
        )
        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=tmp_path / "pd",
            request=_t2v(),
            result=VideoResult(
                status=VideoStatus(media_id="media-w", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=None,
                project_id="proj-v",
                workflow_id="wf-w",
            ),
        )
        asset = recorder.repository.get_asset_by_flow_media_id("default", "media-w")
        assert asset is not None and asset.flow_workflow_id == "wf-w"


def test_recording_a_started_video_twice_is_a_no_op(tmp_path: Path) -> None:
    """#898 item 4: a second start for a known media id raised DataIntegrityError."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        recorder.record_started_video(
            profile_name="default", profile_dir=tmp_path / "pd", request=_t2v(), started=_started()
        )
        # A retry that names no workflow id (the labs shape) must not wipe the first one.
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "pd",
            request=_t2v(),
            started=_started(workflow=None),
        )
        assert store.conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 1
        assert store.conn.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 1
        asset = recorder.repository.get_asset_by_flow_media_id("default", "media-v")
        assert asset is not None and asset.flow_workflow_id == "wf-v"


def test_a_start_recorded_after_completion_leaves_the_clip_alone(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        recorder.record_started_video(
            profile_name="default", profile_dir=tmp_path / "pd", request=_t2v(), started=_started()
        )
        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=tmp_path / "pd",
            request=_t2v(),
            result=VideoResult(
                status=VideoStatus(media_id="media-v", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=None,
                project_id="proj-v",
            ),
        )
        recorder.record_started_video(
            profile_name="default", profile_dir=tmp_path / "pd", request=_t2v(), started=_started()
        )
        row = store.conn.execute(
            "SELECT status, flow_workflow_id FROM assets WHERE flow_media_id='media-v'"
        ).fetchone()
        assert (row[0], row[1]) == ("MEDIA_GENERATION_STATUS_SUCCESSFUL", "wf-v")


def test_a_video_into_an_existing_project_keeps_its_title(tmp_path: Path) -> None:
    """#1022: ``record_started_video`` always passes ``"gflow-cli video"``; on a project the
    ledger already knows, that placeholder used to replace the real title."""
    from gflow_cli.data.models import ProjectRecord

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")
        repo.upsert_profile("default", tmp_path / "profile_default")
        repo.upsert_project(
            ProjectRecord(
                id="p1",
                profile_name="default",
                flow_project_id="flow-project-1",
                title="my-project",
                source="gflow-cli",
            )
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=GenerateVideoRequest(prompt="a red apple"),
            started=VideoStarted(media_id="m1", project_id="flow-project-1"),
        )

        project = repo.get_project("default", "flow-project-1")
        assert project is not None
        assert (project.title, project.source) == ("my-project", "gflow-cli")


def test_an_in_place_extend_marks_stale_local_copy_and_records_new_download(tmp_path: Path) -> None:
    """#1299: an in-place extend must not leave the pre-extend download's local_files
    row (old bytes and sha256) as the verified local copy; after the extend, the stale copy
    must be marked (sha256 cleared) so verified_local_path does not return it, and the new
    download must be recorded and returned."""
    import hashlib

    from gflow_cli.data.models import LocalFileRecord
    from gflow_cli.data.repository import verified_local_path

    pre_file = tmp_path / "pre_extend.mp4"
    pre_file.write_bytes(b"original-7s-video")
    new_file = tmp_path / "post_extend.mp4"
    new_file.write_bytes(b"grown-11s-extended-video")
    real_old_sha = hashlib.sha256(b"original-7s-video").hexdigest()

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = _catalog_with_source(store, tmp_path)
        repo.upsert_local_file(
            LocalFileRecord(
                id="lf-old",
                profile_name="p",
                asset_id="src",
                path=pre_file,
                media_type="video/mp4",
                bytes=len(b"original-7s-video"),
                sha256=real_old_sha,
            )
        )
        asset_before = repo.get_asset_by_flow_media_id("p", _EXT_MEDIA)
        assert asset_before is not None
        assert verified_local_path(asset_before.local_files[0]) == pre_file.resolve()

        recorder = OperationRecorder(repo, prompt_mode="store")
        recorder.record_extended_in_place(
            profile_name="p",
            media_id=_EXT_MEDIA,
            workflow_id="new-wf",
            model_key="macaron_cookie_extend_4s",
            local_path=new_file,
        )

        asset_after = repo.get_asset_by_flow_media_id("p", _EXT_MEDIA)
        assert asset_after is not None

        # The pre-extend copy is kept in the catalog, sha256 intact, but superseded...
        stale = store.conn.execute(
            "SELECT sha256, superseded_at FROM local_files WHERE path = ?",
            (str(pre_file.resolve()),),
        ).fetchone()
        assert stale["sha256"] == real_old_sha
        assert stale["superseded_at"] is not None
        # ...so the lookup no longer lists it as a live file.
        assert pre_file.resolve() not in [f.path for f in asset_after.local_files]

        new_copy = next(f for f in asset_after.local_files if f.path == new_file.resolve())
        assert new_copy.sha256 is not None
        assert verified_local_path(new_copy) == new_file.resolve()

        verified_paths = [
            p for f in asset_after.local_files if (p := verified_local_path(f)) is not None
        ]
        assert verified_paths == [new_file.resolve()]


def test_record_completed_video_leaves_started_extend_completed_with_local_file(
    tmp_path: Path,
) -> None:
    """#1299 Item 1: a successful Veo-key extend returning a new media id must leave its
    catalog row completed (MEDIA_GENERATION_STATUS_SUCCESSFUL) rather than pending, and
    record the downloaded file in local_files."""
    from gflow_cli.api.video_extend import ExtendStarted
    from gflow_cli.data.repository import verified_local_path

    out_file = tmp_path / "extended_seg.mp4"
    out_file.write_bytes(b"new-extension-segment")

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")
        recorder.record_started_extend(
            profile_name="p",
            profile_dir=tmp_path,
            project_id=_EXT_PROJECT,
            aspect="16:9",
            started=ExtendStarted(
                media_id="new-ext-media-1",
                workflow_id="wf-ext-1",
                model_key="veo_3_1_extension_lite",
                unit_cost=10,
            ),
        )

        row_pending = store.conn.execute(
            "SELECT status FROM assets WHERE flow_media_id='new-ext-media-1'"
        ).fetchone()
        assert row_pending is not None
        assert row_pending[0] == "pending"
        asset_pending = repo.get_asset_by_flow_media_id("p", "new-ext-media-1")
        assert asset_pending is not None
        assert len(asset_pending.local_files) == 0

        recorder.record_completed_video(
            profile_name="p",
            _profile_dir=tmp_path,
            result=VideoResult(
                status=VideoStatus(
                    media_id="new-ext-media-1",
                    status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
                ),
                local_path=out_file,
                project_id=_EXT_PROJECT,
                workflow_id="wf-ext-1",
            ),
        )

        row_done = store.conn.execute(
            "SELECT status, model FROM assets WHERE flow_media_id='new-ext-media-1'"
        ).fetchone()
        assert row_done is not None
        assert row_done[0] == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        assert row_done[1] == "veo_3_1_extension_lite"
        asset_done = repo.get_asset_by_flow_media_id("p", "new-ext-media-1")
        assert asset_done is not None
        assert asset_done.metadata_json == {"unit_cost": 10}
        assert len(asset_done.local_files) == 1
        assert verified_local_path(asset_done.local_files[0]) == out_file.resolve()


def test_record_extended_in_place_with_cloud_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1299 Item 1: an in-place extend saved to cloud storage must record its cloud provider
    and cloud URI in local_files rather than treating it as a local file with path 'gs://...'."""
    from gflow_cli.storage import CloudStorageInfo

    cloud_target = tmp_path / "gs_bucket_clip.mp4"
    cloud_info = CloudStorageInfo(provider="gcs", uri="gs://my-bucket/extended.mp4")

    monkeypatch.setattr(
        "gflow_cli.storage.cloud_info_from_path",
        lambda p: cloud_info if p == cloud_target else None,
    )

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = _catalog_with_source(store, tmp_path)
        recorder = OperationRecorder(repo, prompt_mode="store")
        recorder.record_extended_in_place(
            profile_name="p",
            media_id=_EXT_MEDIA,
            workflow_id="new-wf",
            model_key="macaron_cookie_extend_4s",
            local_path=cloud_target,
        )
        row = store.conn.execute(
            "SELECT storage_provider, cloud_uri, path FROM local_files WHERE asset_id='src'"
        ).fetchone()
        assert row is not None
        assert row["storage_provider"] == "gcs"
        assert row["cloud_uri"] == "gs://my-bucket/extended.mp4"


def test_in_place_extend_keeps_doctor_clean_and_supersedes_stale_copy(tmp_path: Path) -> None:
    """#1299 Item 2 & 7: in-place extend must mark stale copies without NULLing sha256 so doctor
    reports no sha256_null finding, and verified_local_path returns only the new file."""
    import hashlib

    from gflow_cli.data.models import LocalFileRecord
    from gflow_cli.data.repository import verified_local_path
    from gflow_cli.services.doctor import _check_sha256_null

    pre_file = tmp_path / "pre.mp4"
    pre_file.write_bytes(b"initial-segment")
    pre_sha = hashlib.sha256(b"initial-segment").hexdigest()

    new_file = tmp_path / "grown.mp4"
    new_file.write_bytes(b"grown-segment-data")

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = _catalog_with_source(store, tmp_path)
        repo.upsert_local_file(
            LocalFileRecord(
                id="lf-old",
                profile_name="p",
                asset_id="src",
                path=pre_file,
                media_type="video/mp4",
                bytes=len(b"initial-segment"),
                sha256=pre_sha,
            )
        )
        recorder = OperationRecorder(repo, prompt_mode="store")
        recorder.record_extended_in_place(
            profile_name="p",
            media_id=_EXT_MEDIA,
            workflow_id="new-wf",
            model_key="macaron_cookie_extend_4s",
            local_path=new_file,
        )

        findings = _check_sha256_null(store.conn)
        assert findings == [], f"doctor flagged: {findings}"

        # The stale row stays in the catalog, sha256 intact, marked superseded...
        stale = store.conn.execute(
            "SELECT sha256, superseded_at FROM local_files WHERE id = 'lf-old'"
        ).fetchone()
        assert stale["sha256"] == pre_sha
        assert stale["superseded_at"] is not None

        # ...but no lookup reader sees it: `gflow data media`, MCP task results and the
        # resolvers all read AssetLookup.local_files, so the current file is the only copy.
        asset = repo.get_asset_by_flow_media_id("p", _EXT_MEDIA)
        assert asset is not None
        assert [f.path for f in asset.local_files] == [new_file.resolve()]
        assert verified_local_path(asset.local_files[0]) == new_file.resolve()


def test_a_separate_clip_extend_records_its_run_path(tmp_path: Path) -> None:
    """#1554: the new clip's row exists from submit (pending), so completion takes the
    status-only branch; it must still record the browser the run used, which MCP reports."""
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_extend import ExtendOutcome
    from gflow_cli.api.video_extend import ExtendStarted

    new = "37930141-ee54-4fe2-9f60-9eb959ca11ff"
    out = tmp_path / "x.mp4"
    out.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(_catalog_with_source(store, tmp_path), prompt_mode="store")
        recorder.record_started_extend(
            profile_name="p",
            profile_dir=tmp_path,
            project_id=_EXT_PROJECT,
            aspect="16:9",
            started=ExtendStarted(
                media_id=new, workflow_id="new-wf", model_key="veo_3_1_extension_lite", unit_cost=10
            ),
        )
        record = GenerationRecord(
            workflow_id="new-wf",
            project_id=_EXT_PROJECT,
            media_id=new,
            status=3,
            video_url=None,
            poster_url=None,
            size_bytes=None,
        )
        recorder.record_migrated_extend(
            out,
            profile_name="p",
            profile_dir=tmp_path,
            media_id=_EXT_MEDIA,
            project_id=_EXT_PROJECT,
            outcome=ExtendOutcome(
                record=record,
                video=None,
                model_key="veo_3_1_extension_lite",
                aspect="16:9",
                scene_id=None,
            ),
            visibility="headless",
        )
        raw = store.conn.execute(
            "SELECT metadata_json FROM assets WHERE flow_media_id = ?", (new,)
        ).fetchone()[0]
    meta = json.loads(str(raw))
    assert (meta["route"], meta["visibility"], meta["retried"]) == ("ui", "headless", False)


def test_a_newer_cloud_copy_supersedes_one_with_no_hash_2060(tmp_path: Path) -> None:
    """Cloud rows store no sha256, so "keep an identical copy" must not keep them all."""
    from gflow_cli.data.models import LocalFileRecord

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = _catalog_with_source(store, tmp_path)
        for row_id in ("old", "new"):
            repo.upsert_local_file(
                LocalFileRecord(
                    id=f"lf-{row_id}",
                    profile_name="p",
                    asset_id="src",
                    path=None,
                    media_type="video/mp4",
                    bytes=1,
                    sha256=None,
                    storage_provider="gcs",
                    cloud_uri=f"gs://bucket/{row_id}.mp4",
                ),
                supersede_existing=True,
            )
        rows = dict(store.conn.execute("SELECT id, superseded_at FROM local_files").fetchall())

    assert rows["lf-old"] is not None
    assert rows["lf-new"] is None


def test_the_latest_local_path_is_the_active_copy_2060(tmp_path: Path) -> None:
    """A repeat download reactivates the older row, so the newest row can be the superseded one."""
    from gflow_cli.data.models import LocalFileRecord

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = _catalog_with_source(store, tmp_path)
        for row_id, name, digest in (("a", "a.mp4", "1"), ("b", "b.mp4", "2"), ("a", "a.mp4", "1")):
            repo.upsert_local_file(
                LocalFileRecord(
                    id=f"lf-{row_id}",
                    profile_name="p",
                    asset_id="src",
                    path=tmp_path / name,
                    media_type="video/mp4",
                    bytes=1,
                    sha256=digest * 64,
                ),
                supersede_existing=True,
            )
        latest = repo._latest_local_path("src")
        # Every row superseded still yields a path, not None.
        store.conn.execute("UPDATE local_files SET superseded_at = '2026-01-01'")
        fallback = repo._latest_local_path("src")

    assert latest == tmp_path / "a.mp4"
    assert fallback is not None


def test_an_active_cloud_copy_does_not_hide_the_local_path_2060(tmp_path: Path) -> None:
    """``_latest_local_path`` reads local rows only; a cloud row holds a URI."""
    from gflow_cli.data.models import LocalFileRecord

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = _catalog_with_source(store, tmp_path)
        for row_id, path, cloud in (
            ("local", tmp_path / "a.mp4", None),
            ("cloud", None, "gs://bucket/a.mp4"),
        ):
            repo.upsert_local_file(
                LocalFileRecord(
                    id=f"lf-{row_id}",
                    profile_name="p",
                    asset_id="src",
                    path=path,
                    media_type="video/mp4",
                    bytes=1,
                    sha256=None,
                    storage_provider=None if cloud is None else "gcs",
                    cloud_uri=cloud,
                ),
                supersede_existing=True,
            )
        latest = repo._latest_local_path("src")

    assert latest == tmp_path / "a.mp4"


def _record_with_steps(store: DataStore, tmp_path: Path, prompt_mode: str) -> None:
    from gflow_cli.tools.invocation import AppliedTool

    first = AppliedTool("first", "1", "m-secret", "a" * 64, (("style", "opt-secret"),), text="mid")
    last = AppliedTool("second", "2", None, "b" * 64, outcome="skipped", earlier=(first,))
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    OperationRecorder(DataRepository(store), prompt_mode=prompt_mode).record_generated_images(  # type: ignore[arg-type]
        profile_name="default",
        profile_dir=tmp_path / "profile_default",
        project=ProjectInfo(project_id="p1", title="t"),
        request=GenerateImageRequest(
            prompt="mid",
            aspect=Aspect.PORTRAIT,
            model=Model.NARWHAL,
            original_prompt="cat",
            tool=last,
        ),
        images=[_generated_image()],
        saved_paths=[saved],
        input_media_ids=[],
        operation_kind="t2i",
    )


def test_every_tool_step_is_recorded_and_tool_stays_the_last_applied(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        _record_with_steps(store, tmp_path, "store")
        row = store.conn.execute("SELECT metadata_json FROM operations").fetchone()
        metadata = json.loads(row["metadata_json"])
        assert [(t["name"], t["outcome"], t.get("text")) for t in metadata["tools"]] == [
            ("first", "applied", "mid"),
            ("second", "skipped", None),
        ]
        assert metadata["tool"]["name"] == "first"  # what readers of the old field expect


def test_redacted_mode_stores_no_text_of_any_tool_step(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        _record_with_steps(store, tmp_path, "redacted")
        row = store.conn.execute("SELECT * FROM operations").fetchone()
        stored = json.dumps([row[key] for key in row.keys()])  # noqa: SIM118 - sqlite3.Row
        for secret in ("mid", "cat", "m-secret", "opt-secret"):
            assert f'"{secret}' not in stored and f'\\"{secret}' not in stored
        tools = json.loads(row["metadata_json"])["tools"]
        assert [(t["name"], t["outcome"]) for t in tools] == [
            ("first", "applied"),
            ("second", "skipped"),
        ]


def test_a_skipped_only_chain_writes_no_tool_field(tmp_path: Path) -> None:
    """`tool` has always meant "a tool rewrote this prompt"."""
    from gflow_cli.tools.invocation import AppliedTool

    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        metadata = recorder._generation_metadata(  # pyright: ignore[reportPrivateUsage]
            GenerateImageRequest(
                prompt="cat",
                aspect=Aspect.PORTRAIT,
                model=Model.NARWHAL,
                tool=AppliedTool("t", "1", None, "a" * 64, outcome="skipped"),
            )
        )
    assert "tool" not in metadata
    assert [t["outcome"] for t in metadata["tools"]] == ["skipped"]  # type: ignore[index]


def test_relocate_and_record_persists_completed_clip_when_single_move_fails_2066(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2066: a single-clip move failure records the completed asset and its kept file."""
    import errno

    from gflow_cli import paths
    from gflow_cli.data.recorder import relocate_and_record_completed_video
    from gflow_cli.errors import ConfigurationError

    staged = tmp_path / "staged.mp4"
    staged.write_bytes(b"mp4-bytes")
    target = tmp_path / "dest.mp4"
    target.write_bytes(b"old-bytes")

    def refuse_overwrite(_src: object, _dst: object) -> None:
        raise FileExistsError(errno.EEXIST, "mount refuses rename over existing")

    monkeypatch.setattr(paths.os, "replace", refuse_overwrite)

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        repo.upsert_profile("default", tmp_path / "profile_default")
        recorder = OperationRecorder(repo, prompt_mode="store")
        request = GenerateVideoRequest(
            prompt="video prompt", mode=Mode.T2V, aspect=VideoAspect.PORTRAIT
        )
        result = VideoResult(
            status=VideoStatus(
                media_id="media-move-fail",
                status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
            ),
            local_path=staged,
            project_id="proj-1",
            workflow_id="wf-1",
        )
        errors: list[Exception] = []
        with pytest.raises(ConfigurationError) as raised:
            relocate_and_record_completed_video(
                recorder,
                profile_name="default",
                profile_dir=tmp_path / "profile_default",
                request=request,
                result=result,
                output_file=target,
                on_error=lambda exc, _item: errors.append(exc),
            )

        assert not errors
        asset = repo.get_asset_by_flow_media_id("default", "media-move-fail")
        assert asset is not None
        assert asset.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        assert [f.path for f in asset.local_files] == [staged.resolve()]
    assert raised.value.charged == "yes"
    assert raised.value.completed_media_ids == ["media-move-fail"]
    assert str(staged) in raised.value.detail
    assert staged.read_bytes() == b"mp4-bytes"


def test_an_unreadable_staging_folder_does_not_replace_the_delivery_error_2066(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe for the kept file fails too: the billed clip's error still reaches the caller."""
    from gflow_cli import paths
    from gflow_cli.data.recorder import relocate_and_record_completed_video
    from gflow_cli.errors import ConfigurationError

    staged = tmp_path / "staged.mp4"
    staged.write_bytes(b"new-bytes")

    def denied(*_args: object) -> bool:
        raise PermissionError("denied")

    def lose_access(_src: object, _dst: object) -> None:
        monkeypatch.setattr(Path, "is_file", denied)
        raise PermissionError("denied")

    monkeypatch.setattr(paths, "_WINDOWS", False)
    monkeypatch.setattr(paths.os, "replace", lose_access)
    result = VideoResult(
        status=VideoStatus(media_id="m1", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        local_path=staged,
        project_id="proj-1",
        workflow_id="wf-1",
    )
    with pytest.raises(ConfigurationError) as raised:
        relocate_and_record_completed_video(
            MagicMock(),
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            request=None,
            result=result,
            output_file=tmp_path / "out" / "clip.mp4",
            on_error=lambda _exc, _item: None,
        )

    assert raised.value.completed_media_ids == ["m1"]
    assert (raised.value.charged, raised.value.clip_on_disk) == ("yes", False)


@pytest.mark.parametrize(("status", "live"), [("SUCCESSFUL", 0), ("FAILED", 1)])
def test_an_edit_in_place_without_a_verified_file_retires_the_old_copy_2066(
    tmp_path: Path, status: str, live: int
) -> None:
    """A finished edit replaced the clip: the file from before it must not be assembled again."""
    from gflow_cli.api.video import EditVideoRequest

    media_id = "00000000-0000-0000-0000-000000000012"
    before = tmp_path / "before.mp4"
    before.write_bytes(b"before the edit")
    made = GenerateVideoRequest(prompt="origin", mode=Mode.T2V, aspect=VideoAspect.LANDSCAPE)
    edit = EditVideoRequest(prompt="brighten", source_media_id=media_id)
    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        repo.upsert_profile("default", tmp_path)
        recorder = OperationRecorder(repo, prompt_mode="store")
        for request, state, path in ((made, "SUCCESSFUL", before), (edit, status, None)):
            recorder.record_completed_video(
                profile_name="default",
                _profile_dir=tmp_path,
                request=request,
                result=VideoResult(
                    status=VideoStatus(
                        media_id=media_id, status=f"MEDIA_GENERATION_STATUS_{state}"
                    ),
                    local_path=path,
                    project_id="proj-1",
                    workflow_id="wf-1",
                ),
            )
        asset = repo.get_asset_by_flow_media_id("default", media_id)
    assert asset is not None
    assert len(asset.local_files) == live


@pytest.mark.sharpit(allow_n_plus_one=True)  # two recorded runs of one clip, on purpose
def test_relocate_move_failure_then_failure_handler_writes_one_op_in_place_edit_2066(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2066: an in-place edit move failure leaves one FAILED op and supersedes the old file."""
    import errno

    from gflow_cli import paths
    from gflow_cli.api.video import EditVideoRequest
    from gflow_cli.data.models import OperationKind, OperationStatus
    from gflow_cli.data.recorder import relocate_and_record_completed_video
    from gflow_cli.errors import ConfigurationError

    source_file = tmp_path / "source.mp4"
    source_file.write_bytes(b"original-bytes")
    staged = tmp_path / "staged-edit.mp4"
    staged.write_bytes(b"edited-bytes")
    target = tmp_path / "dest.mp4"
    target.write_bytes(b"old-target")

    def refuse_overwrite(_src: object, _dst: object) -> None:
        raise FileExistsError(errno.EEXIST, "mount refuses rename over existing")

    monkeypatch.setattr(paths.os, "replace", refuse_overwrite)

    media_id = "00000000-0000-0000-0000-000000000011"
    profile_dir = tmp_path / "profile_default"
    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        repo.upsert_profile("default", profile_dir)
        recorder = OperationRecorder(repo, prompt_mode="store")

        source_req = GenerateVideoRequest(
            prompt="origin", mode=Mode.T2V, aspect=VideoAspect.LANDSCAPE
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=profile_dir,
            request=source_req,
            started=VideoStarted(
                media_id=media_id,
                project_id="proj-1",
                flow_operation_id="wf-1",
                workflow_id="wf-1",
            ),
        )
        recorder.record_completed_video(
            profile_name="default",
            _profile_dir=profile_dir,
            request=source_req,
            result=VideoResult(
                status=VideoStatus(media_id=media_id, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=source_file,
                project_id="proj-1",
                workflow_id="wf-1",
            ),
        )

        edit_req = EditVideoRequest(prompt="brighten", source_media_id=media_id)
        recorder.record_started_video(
            profile_name="default",
            profile_dir=profile_dir,
            request=edit_req,
            started=VideoStarted(
                media_id=media_id,
                project_id="proj-1",
                flow_operation_id="wf-edit-2",
                workflow_id="wf-edit-2",
            ),
        )
        edit_result = VideoResult(
            status=VideoStatus(media_id=media_id, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=staged,
            project_id="proj-1",
            workflow_id="wf-edit-2",
        )
        errors: list[Exception] = []
        with pytest.raises(ConfigurationError) as raised:
            relocate_and_record_completed_video(
                recorder,
                profile_name="default",
                profile_dir=profile_dir,
                request=edit_req,
                result=edit_result,
                output_file=target,
                on_error=lambda exc, _item: errors.append(exc),
            )

        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=profile_dir,
            command="video edit",
            mode=OperationKind.EDIT,
            exc=raised.value,
            request=edit_req,
            flow_project_id="proj-1",
            flow_media_ids=[media_id],
        )

        assert not errors
        edit_ops = store.conn.execute(
            "SELECT status, error_type FROM operations WHERE mode = ?",
            (OperationKind.EDIT.value,),
        ).fetchall()
        assert [(r["status"], r["error_type"]) for r in edit_ops] == [
            (OperationStatus.FAILED.value, "configuration")
        ]
        asset = repo.get_asset_by_flow_media_id("default", media_id)
        assert asset is not None
        assert asset.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        assert asset.flow_workflow_id == "wf-edit-2"
        assert [f.path for f in asset.local_files] == [staged.resolve()]
        rows = store.conn.execute(
            "SELECT path, superseded_at FROM local_files WHERE asset_id = ?",
            (asset.id,),
        ).fetchall()
        by_path = {Path(r["path"]): r["superseded_at"] for r in rows}
        assert by_path[source_file.resolve()] is not None
        assert by_path[staged.resolve()] is None

    # The current file is the edited clip, so its history is the edit's.
    history = get_prompt_history(
        db_path=tmp_path / "gflow.db", profile_name="default", media_id=media_id
    )
    assert history["prompt"] == "brighten"


def test_relocate_move_failure_then_failure_handler_writes_one_op_new_media_2066(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2066: a move failure on a new-media clip leaves one FAILED op and the kept local file."""
    import errno

    from gflow_cli import paths
    from gflow_cli.data.models import OperationKind, OperationStatus
    from gflow_cli.data.recorder import relocate_and_record_completed_video
    from gflow_cli.errors import ConfigurationError

    staged = tmp_path / "staged-t2v.mp4"
    staged.write_bytes(b"new-bytes")
    target = tmp_path / "dest.mp4"
    target.write_bytes(b"old-target")

    def refuse_overwrite(_src: object, _dst: object) -> None:
        raise FileExistsError(errno.EEXIST, "mount refuses rename over existing")

    monkeypatch.setattr(paths.os, "replace", refuse_overwrite)

    media_id = "media-new-move-fail"
    profile_dir = tmp_path / "profile_default"
    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        repo.upsert_profile("default", profile_dir)
        recorder = OperationRecorder(repo, prompt_mode="store")

        request = GenerateVideoRequest(
            prompt="video prompt", mode=Mode.T2V, aspect=VideoAspect.PORTRAIT
        )
        recorder.record_started_video(
            profile_name="default",
            profile_dir=profile_dir,
            request=request,
            started=VideoStarted(
                media_id=media_id,
                project_id="proj-1",
                flow_operation_id="wf-1",
                workflow_id="wf-1",
            ),
        )
        result = VideoResult(
            status=VideoStatus(media_id=media_id, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=staged,
            project_id="proj-1",
            workflow_id="wf-1",
        )
        errors: list[Exception] = []
        with pytest.raises(ConfigurationError) as raised:
            relocate_and_record_completed_video(
                recorder,
                profile_name="default",
                profile_dir=profile_dir,
                request=request,
                result=result,
                output_file=target,
                on_error=lambda exc, _item: errors.append(exc),
            )

        recorder.record_failed_operation(
            profile_name="default",
            profile_dir=profile_dir,
            command="video t2v",
            mode=OperationKind.T2V,
            exc=raised.value,
            request=request,
            flow_project_id="proj-1",
            flow_media_ids=[media_id],
        )

        assert not errors
        ops = store.conn.execute(
            "SELECT status, error_type FROM operations WHERE mode = ?",
            (OperationKind.T2V.value,),
        ).fetchall()
        assert [(r["status"], r["error_type"]) for r in ops] == [
            (OperationStatus.FAILED.value, "configuration")
        ]
        asset = repo.get_asset_by_flow_media_id("default", media_id)
        assert asset is not None
        assert asset.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        assert [f.path for f in asset.local_files] == [staged.resolve()]


def test_an_unexpected_recording_error_never_replaces_a_delivered_clip(tmp_path: Path) -> None:
    """#2066: the clip is billed and on disk; only the catalog row is missing."""
    from gflow_cli.data.recorder import relocate_and_record_completed_video

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"clip")
    recorder = MagicMock()
    recorder.record_completed_video.side_effect = PermissionError("locked")
    errors: list[Exception] = []

    delivered = relocate_and_record_completed_video(
        recorder,
        profile_name="default",
        profile_dir=tmp_path,
        request=GenerateVideoRequest(prompt="p", mode=Mode.T2V, aspect=VideoAspect.PORTRAIT),
        result=VideoResult(
            status=VideoStatus(media_id="m1", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=clip,
        ),
        output_file=None,
        on_error=lambda exc, _item: errors.append(exc),
    )

    assert delivered.local_path == clip
    assert [type(exc) for exc in errors] == [PermissionError]
