"""Catalog records for images generated through the Gemini API."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli.api.dto import GeneratedImage
from gflow_cli.api.image import Aspect, GenerateImageRequest, Model
from gflow_cli.cli import main
from gflow_cli.data.models import OperationKind
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import DataIntegrityError, FlowApiError

_USAGE = {"total_input_tokens": 11, "total_output_tokens": 1290, "total_tokens": 1301}


def _image(media_name: str) -> GeneratedImage:
    return GeneratedImage(
        media_name=media_name,
        workflow_id="",
        seed=0,
        prompt="a red fox",
        model_name_type="gemini-3-pro-image",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url="",
        dimensions=(768, 1376),
    )


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "gflow.db"


@pytest.fixture
def store(db_path: Path) -> Iterator[DataStore]:
    with DataStore.open(db_path) as opened:
        yield opened


def _recorder(store: DataStore, prompt_mode: str = "store") -> OperationRecorder:
    return OperationRecorder(DataRepository(store), prompt_mode=prompt_mode)  # type: ignore[arg-type]


def _start(
    recorder: OperationRecorder,
    tmp_path: Path,
    *,
    mode: OperationKind = OperationKind.T2I,
    input_asset_ids: tuple[str, ...] = (),
) -> str:
    return recorder.start_api_image(
        profile_dir=tmp_path / "profile_gemini.api",  # never created on disk
        command=f"image {mode.value}",
        mode=mode,
        request=GenerateImageRequest(
            prompt="a red fox", model=Model.NARWHAL, aspect=Aspect.PORTRAIT
        ),
        input_asset_ids=input_asset_ids,
    )


def _add(
    recorder: OperationRecorder, tmp_path: Path, op_id: str, media_name: str, position: int
) -> Path:
    saved = tmp_path / f"{media_name}.png"
    saved.write_bytes(b"png-bytes")
    recorder.add_api_image(
        op_id=op_id,
        image=_image(media_name),
        saved_path=saved,
        position=position,
        interaction_id="interaction-1",
        stored=True,
        usage=_USAGE,
    )
    return saved


def _operations(store: DataStore) -> list[dict[str, object]]:
    return [dict(r) for r in store.conn.execute("SELECT * FROM operations ORDER BY started_at")]


def test_rows_use_the_gemini_profile_and_no_flow_project(store: DataStore, tmp_path: Path) -> None:
    recorder = _recorder(store)
    saved = _add(recorder, tmp_path, _start(recorder, tmp_path), "api-media-1", 0)

    asset = recorder.repository.get_asset_by_flow_media_id("gemini.api", "api-media-1")
    assert asset is not None
    assert asset.flow_project_id is None
    [row] = store.conn.execute("SELECT model FROM assets").fetchall()
    assert row["model"] == "gemini-3-pro-image"
    assert asset.local_files[0].path == saved.resolve()
    assert asset.local_files[0].media_type == "image/png"
    [op] = _operations(store)
    assert op["profile_name"] == "gemini.api"
    assert op["flow_project_id"] is None
    assert op["command"] == "image t2i"
    assert store.conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0


def test_asset_metadata_records_the_interaction(store: DataStore, tmp_path: Path) -> None:
    recorder = _recorder(store)
    _add(recorder, tmp_path, _start(recorder, tmp_path), "api-media-1", 0)

    [row] = store.conn.execute("SELECT metadata_json FROM assets").fetchall()
    assert json.loads(row["metadata_json"]) == {
        "provider": "gemini",
        "interaction_id": "interaction-1",
        "stored": True,
        "usage": _USAGE,
    }


def test_one_operation_holds_both_images_from_started_to_succeeded(
    store: DataStore, tmp_path: Path
) -> None:
    recorder = _recorder(store)
    op_id = _start(recorder, tmp_path)
    assert [o["status"] for o in _operations(store)] == ["started"]

    _add(recorder, tmp_path, op_id, "api-media-1", 0)
    _add(recorder, tmp_path, op_id, "api-media-2", 1)
    recorder.finish_api_image(op_id=op_id, error=None)

    [op] = _operations(store)
    assert op["status"] == "succeeded"
    assert op["completed_at"] is not None
    links = store.conn.execute(
        "SELECT role, position FROM operation_assets WHERE operation_id = ? ORDER BY position",
        (op_id,),
    ).fetchall()
    assert [(r["role"], r["position"]) for r in links] == [("output", 0), ("output", 1)]


def test_error_marks_the_operation_failed_and_keeps_the_saved_image(
    store: DataStore, tmp_path: Path
) -> None:
    recorder = _recorder(store)
    op_id = _start(recorder, tmp_path)
    _add(recorder, tmp_path, op_id, "api-media-1", 0)
    recorder.finish_api_image(op_id=op_id, error=KeyboardInterrupt())

    [op] = _operations(store)
    assert op["status"] == "failed"
    assert op["error_type"] == "KeyboardInterrupt"
    assert op["completed_at"] is not None
    assert recorder.repository.get_asset_by_flow_media_id("gemini.api", "api-media-1")


def test_input_assets_are_linked_to_the_operation(store: DataStore, tmp_path: Path) -> None:
    recorder = _recorder(store)
    _add(recorder, tmp_path, _start(recorder, tmp_path), "api-media-1", 0)
    source = recorder.repository.get_asset_by_flow_media_id("gemini.api", "api-media-1")
    assert source is not None

    op_id = _start(recorder, tmp_path, mode=OperationKind.I2I, input_asset_ids=(source.id,))

    [link] = store.conn.execute(
        "SELECT asset_id, role FROM operation_assets WHERE operation_id = ?", (op_id,)
    ).fetchall()
    assert (link["asset_id"], link["role"]) == (source.id, "input")


def test_redacted_history_stores_no_prompt(store: DataStore, tmp_path: Path) -> None:
    recorder = _recorder(store, "redacted")
    _add(recorder, tmp_path, _start(recorder, tmp_path), "api-media-1", 0)

    [op] = _operations(store)
    assert op["prompt"] is None
    assert op["prompt_hash"]
    assert "a red fox" not in "\n".join(store.conn.iterdump())


@pytest.mark.parametrize("extra", [[], ["--profile", "gemini.api"]])
def test_data_list_images_shows_api_rows(
    store: DataStore,
    db_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra: list[str],
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    recorder = _recorder(store)
    _add(recorder, tmp_path, _start(recorder, tmp_path), "api-media-1", 0)

    result = CliRunner().invoke(main, ["data", "list", "images", "--json", *extra])

    assert result.exit_code == 0, result.output
    assert '"api-media-1"' in result.output
    assert '"gemini.api"' in result.output
    assert not (tmp_path / "profile_gemini.api").exists()


def test_a_failed_input_link_closes_the_started_operation(store: DataStore, tmp_path: Path) -> None:
    with pytest.raises(DataIntegrityError):
        _start(_recorder(store), tmp_path, mode=OperationKind.I2I, input_asset_ids=("no-such",))

    [op] = _operations(store)
    assert op["status"] == "failed"
    assert op["completed_at"] is not None


def test_redacted_mode_stores_no_prompt_text_from_an_error_detail(
    store: DataStore, tmp_path: Path
) -> None:
    recorder = _recorder(store, prompt_mode="redacted")
    op_id = _start(recorder, tmp_path)
    recorder.finish_api_image(op_id=op_id, error=FlowApiError(detail="refused: a red fox"))

    [op] = _operations(store)
    assert op["status"] == "failed"
    assert str(op["error_detail"]).startswith("sha256:")
    assert not any("a red fox" in str(value) for value in op.values())


def test_a_cloud_image_records_its_uri_and_no_local_path(store: DataStore, tmp_path: Path) -> None:
    from gflow_cli.storage import CloudStorageInfo

    recorder = _recorder(store)
    op_id = _start(recorder, tmp_path)
    uri = "gs://bucket/images/2026-12-12/api-media-1_1.jpg"
    recorder.add_api_image(
        op_id=op_id,
        image=_image("api-media-1"),
        saved_path=Path("images/2026-12-12/api-media-1_1.jpg"),  # never on local disk
        position=0,
        interaction_id="interaction-1",
        stored=True,
        usage=_USAGE,
        cloud_info=CloudStorageInfo(uri=uri, provider="gcs"),
    )

    [row] = store.conn.execute("SELECT * FROM local_files").fetchall()
    assert row["cloud_uri"] == uri and row["storage_provider"] == "gcs"
    assert row["path"] == uri  # the repository keys a cloud row by its URI
    assert row["sha256"] is None and row["bytes"] is None
    assert row["media_type"] == "image/jpeg"


def test_asset_model_is_read_by_catalog_id(store: DataStore, tmp_path: Path) -> None:
    recorder = _recorder(store)
    _add(recorder, tmp_path, _start(recorder, tmp_path), "api-media-1", 0)
    asset = recorder.repository.get_asset_by_flow_media_id("gemini.api", "api-media-1")
    assert asset is not None

    assert recorder.repository.get_asset_model(asset.id) == "gemini-3-pro-image"
    assert recorder.repository.get_asset_model("no-such-asset") is None


def test_add_api_image_without_saved_path_catalogs_asset_only(
    store: DataStore, tmp_path: Path
) -> None:
    """#2074: an image whose file was not saved still gets its asset row and interaction id."""
    recorder = _recorder(store)
    op_id = _start(recorder, tmp_path)
    recorder.add_api_image(
        op_id=op_id,
        image=_image("api-unsaved-1"),
        saved_path=None,
        position=0,
        interaction_id="interaction-unsaved",
        stored=True,
        usage=_USAGE,
    )

    asset = recorder.repository.get_asset_by_flow_media_id("gemini.api", "api-unsaved-1")
    assert asset is not None
    assert asset.local_files == []
    assert asset.metadata_json["interaction_id"] == "interaction-unsaved"
