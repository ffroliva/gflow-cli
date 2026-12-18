"""Provider ownership checks for media ids crossing into Flow routes."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli.data.models import AssetRecord, LocalFileRecord
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore

_GEMINI_MEDIA_ID = "5a80906f-31cc-4a87-9782-95f14bb165ce"
_FLOW_PROJECT_ID = "ffb768fb-cf2d-48b7-a135-92978667c37d"


def _fail_envelope(output: str) -> dict[str, Any]:
    """The `--json` failure document, skipping any log line printed before it."""
    decoder = json.JSONDecoder()
    for index, char in enumerate(output):
        if char != "{":
            continue
        try:
            document, _ = decoder.raw_decode(output, index)
        except ValueError:
            continue
        if isinstance(document, dict) and document.get("status") == "fail":
            return document
    raise AssertionError(f"no --json failure envelope in: {output!r}")


@pytest.fixture
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "catalog.db"
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        repo.upsert_profile("gemini.api", Path("/profiles/gemini.api"))
        repo.upsert_profile("flow", Path("/profiles/flow"))
        repo.upsert_asset(
            replace(
                AssetRecord.minimal_image(
                    id="gemini-asset",
                    profile_name="gemini.api",
                    flow_project_id=None,
                    flow_media_id=_GEMINI_MEDIA_ID,
                ),
                flow_workflow_id="gemini-workflow",
            )
        )
        repo.upsert_asset(
            AssetRecord.minimal_image(
                id="flow-asset",
                profile_name="flow",
                flow_project_id="flow-project",
                flow_media_id="flow-media-id",
            )
        )
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))
    from gflow_cli.config import reset_settings

    reset_settings()
    return db


def test_lookup_on_a_fresh_home_does_not_create_the_catalog() -> None:
    from gflow_cli.config import get_settings
    from gflow_cli.services.provider_media import refuse_provider_media

    assert refuse_provider_media([_GEMINI_MEDIA_ID], route="test.flow") is None
    assert not get_settings().resolved_db_path().exists()


def test_movie_dry_run_on_a_fresh_home_does_not_create_the_catalog(tmp_path: Path) -> None:
    from gflow_cli.cli import main
    from gflow_cli.config import get_settings

    manifest = tmp_path / "movie.toml"
    manifest.write_text(
        'title = "F"\nproject = "p"\n\n[instructions]\n\n[[instructions.card]]\n'
        f'title = "look"\ntext = "x"\nref = ["{_GEMINI_MEDIA_ID}"]\n\n'
        '[[scenes]]\nid = "a"\naction = "b"\n',
        encoding="utf-8",
    )
    result = CliRunner().invoke(main, ["movie", "run", str(manifest), "--dry-run"])
    assert result.exit_code == 0, result.output
    assert not get_settings().resolved_db_path().exists()


def test_refuses_ids_owned_only_by_gemini_api(catalog: Path) -> None:
    from gflow_cli.errors import ConfigurationError, exit_code_for
    from gflow_cli.services.provider_media import refuse_provider_media

    with pytest.raises(ConfigurationError, match="Gemini API") as excinfo:
        refuse_provider_media([_GEMINI_MEDIA_ID], route="test.flow")

    assert exit_code_for(excinfo.value) == 11


def test_unknown_and_flow_ids_pass_unchanged(catalog: Path) -> None:
    from gflow_cli.services.provider_media import refuse_provider_media

    assert refuse_provider_media(["unknown-media-id", "flow-media-id"], route="test.flow") is None


def test_corrupt_catalog_does_not_block_flow_id(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.errors import DataStoreError
    from gflow_cli.services.provider_media import refuse_provider_media

    opened: list[object] = []

    def broken(*args, **_kwargs):
        opened.append(args)
        raise DataStoreError(detail="locked", route="test")

    monkeypatch.setattr("gflow_cli.services.provider_media.DataStore.open_readonly", broken)
    assert refuse_provider_media([_GEMINI_MEDIA_ID], route="test.flow") is None
    assert opened


def test_sqlite_error_during_provider_lookup_does_not_escape(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.provider_media import refuse_provider_media

    def broken(*_args, **_kwargs):
        import sqlite3

        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(
        "gflow_cli.services.provider_media.DataRepository.find_assets_by_any_id", broken
    )
    assert refuse_provider_media([_GEMINI_MEDIA_ID], route="test.flow") is None


@pytest.mark.parametrize("identifier", ["gemini-asset", "gemini-workflow"])
def test_refuses_gemini_local_and_workflow_ids(catalog: Path, identifier: str) -> None:
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.services.provider_media import refuse_provider_media

    with pytest.raises(ConfigurationError, match="Gemini API"):
        refuse_provider_media([identifier], route="test.flow")


def test_duplicate_id_with_any_flow_owner_is_not_refused(catalog: Path) -> None:
    from gflow_cli.services.provider_media import refuse_provider_media

    with DataStore.open(catalog) as store:
        repo = DataRepository(store)
        repo.upsert_asset(
            AssetRecord.minimal_image(
                id="flow-duplicate",
                profile_name="flow",
                flow_project_id="flow-project",
                flow_media_id=_GEMINI_MEDIA_ID,
            )
        )

    assert refuse_provider_media([_GEMINI_MEDIA_ID], route="test.flow") is None


@pytest.mark.asyncio
async def test_data_media_check_refuses_gemini_image_before_browser(catalog: Path) -> None:
    from gflow_cli.errors import ConfigurationError, exit_code_for
    from gflow_cli.services.media_recovery import check_media

    with pytest.raises(ConfigurationError) as excinfo:
        await check_media(media_id=_GEMINI_MEDIA_ID, profile=None)

    assert exit_code_for(excinfo.value) == 11
    assert "Gemini API" in str(excinfo.value)


@pytest.mark.asyncio
async def test_mcp_media_check_refuses_before_profile_lock(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp import media_check_tools

    def unexpected(*_args, **_kwargs):
        raise AssertionError("profile lock/browser path was reached")

    monkeypatch.setattr(media_check_tools.common, "_profile_lock", unexpected)

    result = await media_check_tools.gflow_check_media(media_id=_GEMINI_MEDIA_ID)

    assert result["status"] == "error"
    assert "Gemini API" in str(result)


@pytest.mark.asyncio
async def test_data_download_copies_gemini_image_to_requested_output_dir(
    catalog: Path, tmp_path: Path
) -> None:
    from gflow_cli.services.media_recovery import download_media

    image = tmp_path / "gemini.jpg"
    image.write_bytes(b"local image bytes")
    with DataStore.open(catalog) as store:
        repo = DataRepository(store)
        asset = repo.get_asset_by_flow_media_id("gemini.api", _GEMINI_MEDIA_ID)
        assert asset is not None
        repo.upsert_local_file(
            LocalFileRecord(
                id="gemini-local",
                profile_name="gemini.api",
                asset_id=asset.id,
                path=image,
                media_type="image/jpeg",
                bytes=image.stat().st_size,
                sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
            )
        )

    output = tmp_path / "downloads"
    result = await download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=output)

    assert result.path == output / f"{_GEMINI_MEDIA_ID}.jpg"
    assert result.path.read_bytes() == image.read_bytes()
    assert result.bytes == len(b"local image bytes")
    with DataStore.open(catalog) as store:
        copied = DataRepository(store).get_asset_by_flow_media_id("gemini.api", _GEMINI_MEDIA_ID)
    assert copied is not None
    assert any(local.path == result.path for local in copied.local_files)


@pytest.mark.asyncio
async def test_failed_gemini_local_copy_is_typed_and_uncharged(
    catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.errors import GFlowError
    from gflow_cli.services import media_recovery

    image = tmp_path / "gemini.jpg"
    image.write_bytes(b"local image bytes")
    with DataStore.open(catalog) as store:
        repo = DataRepository(store)
        asset = repo.get_asset_by_flow_media_id("gemini.api", _GEMINI_MEDIA_ID)
        assert asset is not None
        repo.upsert_local_file(
            LocalFileRecord(
                id="gemini-local-copy-fail",
                profile_name="gemini.api",
                asset_id=asset.id,
                path=image,
                media_type="image/jpeg",
                bytes=image.stat().st_size,
                sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
            )
        )

    def fail_copy(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(media_recovery.shutil, "copy2", fail_copy)
    with pytest.raises(GFlowError) as caught:
        await media_recovery.download_media(
            media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=tmp_path / "downloads"
        )
    assert caught.value.charged == "no"


@pytest.mark.asyncio
async def test_data_download_without_output_dir_returns_stored_gemini_path(
    catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.media_recovery import download_media

    image = tmp_path / "gemini.jpg"
    image.write_bytes(b"local image bytes")
    with DataStore.open(catalog) as store:
        repo = DataRepository(store)
        asset = repo.get_asset_by_flow_media_id("gemini.api", _GEMINI_MEDIA_ID)
        assert asset is not None
        repo.upsert_local_file(
            LocalFileRecord(
                id="gemini-local-no-copy",
                profile_name="gemini.api",
                asset_id=asset.id,
                path=image,
                media_type="image/jpeg",
                bytes=image.stat().st_size,
                sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
            )
        )
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path / "default-output"))

    result = await download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=None)

    assert result.path == image
    assert not (tmp_path / "default-output").exists()


@pytest.mark.parametrize("media_id", [_GEMINI_MEDIA_ID, _GEMINI_MEDIA_ID.upper()])
def test_media_trash_cli_project_without_profile_refuses_gemini_id(
    catalog: Path, monkeypatch: pytest.MonkeyPatch, media_id: str
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli.api import flow_wire
    from gflow_cli.cli import main

    monkeypatch.setattr("gflow_cli.profile_store.resolve_profile", lambda _profile: "flow")
    monkeypatch.setattr(flow_wire, "direct_trash_media", AsyncMock())
    result = CliRunner().invoke(
        main,
        ["media", "trash", media_id, "--project", _FLOW_PROJECT_ID, "--yes"],
    )

    assert result.exit_code == 11, result.output
    assert "Gemini API" in result.output
    flow_wire.direct_trash_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_media_trash_without_project_refuses_gemini_id(catalog: Path) -> None:
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.services.media_trash import trash_media_service

    with pytest.raises(ConfigurationError, match="Gemini API"):
        await trash_media_service(_GEMINI_MEDIA_ID)


@pytest.mark.asyncio
async def test_data_download_refuses_gemini_image_without_verified_local_file(
    catalog: Path,
) -> None:
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.services.media_recovery import download_media

    with pytest.raises(ConfigurationError, match="no verified local image"):
        await download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=None)


def test_cli_data_download_passes_requested_output_directory(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock, patch

    from click.testing import CliRunner

    from gflow_cli.cli import main
    from gflow_cli.services.media_recovery import DownloadedMedia

    output = tmp_path / "requested"
    result = DownloadedMedia(
        media_id=_GEMINI_MEDIA_ID,
        workflow_id="",
        profile_name="gemini.api",
        project_id="",
        path=output / "image.png",
        bytes=7,
    )
    with patch("gflow_cli.cli_data.download_media", new=AsyncMock(return_value=result)) as download:
        cli_result = CliRunner().invoke(
            main, ["data", "download", _GEMINI_MEDIA_ID, "--out", str(output)]
        )

    assert cli_result.exit_code == 0, cli_result.output
    assert download.call_args.kwargs["out_dir"] == output


def test_image_i2i_refuses_gemini_id_before_browser(catalog: Path, monkeypatch) -> None:
    from gflow_cli.cli_image import image

    def unexpected(*_args, **_kwargs):
        raise AssertionError("Flow browser path was reached")

    monkeypatch.setattr("gflow_cli.cli_image._resolve_profile", lambda _profile: "flow")
    monkeypatch.setattr("gflow_cli.cli_image.default_project", lambda *_a, **_k: "flow-project")
    monkeypatch.setattr("gflow_cli.cli_image._make_provider_dir", lambda _profile: Path("/tmp"))
    monkeypatch.setattr("gflow_cli.cli_image.FlowApiClient", unexpected)
    result = CliRunner().invoke(image, ["i2i", "edit", "--ref", _GEMINI_MEDIA_ID])

    assert result.exit_code == 11, result.output
    assert "Gemini API" in result.output


def test_image_upscale_refuses_gemini_id_before_browser(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.cli_image import image

    monkeypatch.setattr("gflow_cli.cli_image._resolve_profile", lambda _profile: "flow")
    monkeypatch.setattr(
        "gflow_cli.cli_image._lookup_project_in_catalog", lambda *_args: "flow-project"
    )
    monkeypatch.setattr("gflow_cli.cli_image._make_provider_dir", lambda _profile: Path("/tmp"))
    result = CliRunner().invoke(
        image,
        ["upscale", _GEMINI_MEDIA_ID, "--scale", "2k", "--project", _FLOW_PROJECT_ID],
    )

    assert result.exit_code == 11, result.output
    assert "Gemini API" in result.output


def test_i2v_refuses_gemini_frame_before_building_flow_client(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.cli_video import video

    monkeypatch.setattr("gflow_cli.cli_video._resolve_profile", lambda _profile: "flow")
    monkeypatch.setattr("gflow_cli.cli_video.default_project", lambda *_a, **_k: "flow-project")
    monkeypatch.setattr("gflow_cli.cli_video._make_provider_dir", lambda _profile: Path("/tmp"))
    client_built = False

    def unexpected_client(*_args, **_kwargs):
        nonlocal client_built
        client_built = True
        raise AssertionError("Flow client was built")

    monkeypatch.setattr("gflow_cli.cli_video.FlowApiClient", unexpected_client)

    frame = CliRunner().invoke(video, ["i2v", _GEMINI_MEDIA_ID, "motion"])

    assert frame.exit_code == 11, frame.output
    assert "Gemini API" in frame.output
    assert client_built is False


def test_mcp_flow_payload_resolution_refuses_gemini_id(catalog: Path) -> None:
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.mcp.tools import _resolve_payload_refs

    with DataStore.open(catalog) as store:
        repo = DataRepository(store)
        with pytest.raises(ConfigurationError, match="Gemini API"):
            _resolve_payload_refs(
                repo,
                "flow",
                {"start_image_ref": _GEMINI_MEDIA_ID},
                task_type="i2v",
            )


@pytest.mark.parametrize("identifier", ["gemini-asset", "gemini-workflow"])
@pytest.mark.asyncio
async def test_media_trash_refuses_gemini_local_and_workflow_ids(
    catalog: Path, identifier: str
) -> None:
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.services.media_trash import trash_media_service

    with pytest.raises(ConfigurationError, match="Gemini API"):
        await trash_media_service(identifier, project_id=_FLOW_PROJECT_ID)


@pytest.mark.parametrize(
    "args",
    [
        ["image", "layers", _GEMINI_MEDIA_ID],
        ["image", "svg", "a poster", "--image", _GEMINI_MEDIA_ID],
        ["image", "svg", "a poster", "--ref", _GEMINI_MEDIA_ID],
    ],
)
def test_image_layers_and_svg_cli_refuse_gemini_uuid_with_a_typed_exit(
    catalog: Path, args: list[str]
) -> None:
    from gflow_cli.cli import main

    result = CliRunner().invoke(main, [*args, "--json"])

    assert result.exit_code == 11, result.output
    error = _fail_envelope(result.output)["error"]
    assert error["class"] == "ConfigurationError"
    assert "Gemini API" in error["detail"]


def test_image_layers_mcp_refuses_gemini_uuid(catalog: Path) -> None:
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.mcp.image_layer_tools import _validate_image_arg

    with pytest.raises(ConfigurationError, match="Gemini API"):
        _validate_image_arg(_GEMINI_MEDIA_ID, title="Image layers")


@pytest.mark.asyncio
async def test_instruction_reference_classifier_refuses_gemini_uuid(catalog: Path) -> None:
    from gflow_cli.cli_instructions import classify_refs
    from gflow_cli.errors import ConfigurationError

    with pytest.raises(ConfigurationError, match="Gemini API"):
        await classify_refs(None, "flow-project", (_GEMINI_MEDIA_ID,))


@pytest.mark.asyncio
async def test_mcp_upscale_refuses_gemini_uuid(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp.tools import gflow_upscale_image

    monkeypatch.setattr(
        "gflow_cli.mcp.tools._resolve_and_validate_profile", lambda _profile: "gemini.api"
    )
    result = await gflow_upscale_image(
        media_id=_GEMINI_MEDIA_ID, scale="2k", project=_FLOW_PROJECT_ID
    )
    assert result["status"] == "error"
    assert "Gemini API" in str(result)


@pytest.mark.asyncio
async def test_mcp_extend_refuses_gemini_source_uuid(catalog: Path) -> None:
    from gflow_cli.mcp.video_extend_tools import gflow_extend_video

    result = await gflow_extend_video(
        source=_GEMINI_MEDIA_ID, prompt="continue", project=_FLOW_PROJECT_ID
    )
    assert result["status"] == "error"
    assert "Gemini API" in str(result)


def test_video_upscale_cli_refuses_gemini_uuid(catalog: Path, monkeypatch) -> None:
    from gflow_cli.cli_video_upscale import upscale

    monkeypatch.setattr("gflow_cli.cli_video_upscale._resolve_profile", lambda _profile: "flow")
    monkeypatch.setattr(
        "gflow_cli.cli_video_upscale._make_provider_dir", lambda _profile: Path("/tmp")
    )
    monkeypatch.setattr(
        "gflow_cli.cli_image.resolve_upscale_project_id", lambda **_kwargs: _FLOW_PROJECT_ID
    )
    result = CliRunner().invoke(upscale, [_GEMINI_MEDIA_ID, "--project", _FLOW_PROJECT_ID])

    assert result.exit_code == 11, result.output
    assert "Gemini API" in result.output


def test_video_edit_cli_refuses_gemini_uuid(catalog: Path, monkeypatch) -> None:
    from gflow_cli.cli import main

    monkeypatch.setattr("gflow_cli.cli_video_edit._resolve_profile", lambda _profile: "flow")
    monkeypatch.setattr(
        "gflow_cli.cli_video_edit._make_provider_dir", lambda _profile: Path("/tmp")
    )
    monkeypatch.setattr(
        "gflow_cli.cli_video_edit.resolve_extend_project", lambda **_kwargs: _FLOW_PROJECT_ID
    )
    result = CliRunner().invoke(
        main,
        ["video", "edit", _GEMINI_MEDIA_ID, "edit", "--project", _FLOW_PROJECT_ID],
    )

    assert result.exit_code == 11, result.output
    assert "Gemini API" in result.output


@pytest.mark.asyncio
async def test_mcp_video_edit_refuses_gemini_uuid(catalog: Path) -> None:
    from gflow_cli.mcp.video_edit_tools import gflow_edit_video

    result = await gflow_edit_video(
        source=_GEMINI_MEDIA_ID, prompt="edit", project=_FLOW_PROJECT_ID
    )

    assert result["status"] == "error"
    assert "Gemini API" in str(result)


@pytest.mark.asyncio
async def test_mcp_video_upscale_tail_refuses_gemini_uuid(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp import tools

    monkeypatch.setattr(tools, "_resolve_and_validate_profile", lambda _profile: "flow")
    result = await tools.gflow_upscale_video(media_id=_GEMINI_MEDIA_ID, project=_FLOW_PROJECT_ID)

    assert result["status"] == "error"
    assert "Gemini API" in str(result)


def test_video_extend_cli_refuses_gemini_uuid_before_route_split(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.cli_video import video

    monkeypatch.setattr("gflow_cli.cli_video._resolve_profile", lambda _profile: "flow")
    monkeypatch.setattr("gflow_cli.cli_video._make_provider_dir", lambda _profile: Path("/tmp"))
    monkeypatch.setattr(
        "gflow_cli.cli_video.resolve_extend_project", lambda **_kwargs: _FLOW_PROJECT_ID
    )
    monkeypatch.setattr(
        "gflow_cli.cli_video._extend_session",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("labs extend path reached")),
    )
    monkeypatch.setattr(
        "gflow_cli.cli_video._extend_migrated_session",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("migrated extend path reached")),
    )
    result = CliRunner().invoke(video, ["extend", _GEMINI_MEDIA_ID, "continue", "--yes"])

    assert result.exit_code == 11, result.output
    assert "Gemini API" in result.output


@pytest.mark.asyncio
async def test_mcp_video_flow_uuid_still_reaches_upscale_runner(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp import tools

    monkeypatch.setattr(tools, "_resolve_and_validate_profile", lambda _profile: "flow")
    monkeypatch.setattr(tools, "lookup_project_in_catalog", lambda *_args: _FLOW_PROJECT_ID)

    async def fake_runner(**_kwargs):
        return {"status": "ok"}

    monkeypatch.setattr(tools, "_run_upscale_tool", fake_runner)

    result = await tools.gflow_upscale_video(media_id=_FLOW_PROJECT_ID, project=_FLOW_PROJECT_ID)

    assert result == {"status": "ok"}


def test_flow_uuid_passes_through_image_upscale(
    catalog: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import asyncio
    from types import SimpleNamespace

    from gflow_cli.api.generation_route import Route
    from gflow_cli.cli import main

    calls: list[str] = []

    class Client:
        visibility = SimpleNamespace(value="headless")
        upscale_route = Route.DIRECT

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def upsample_image(self, **kwargs):
            calls.append(kwargs["media_id"])
            return tmp_path / "flow-upscale.png"

    monkeypatch.setattr("gflow_cli.cli_image._resolve_profile", lambda _profile: "flow")
    monkeypatch.setattr("gflow_cli.cli_image._make_provider_dir", lambda _profile: tmp_path)
    monkeypatch.setattr("gflow_cli.cli_image.FlowApiClient", lambda **_kwargs: Client())
    monkeypatch.setattr(
        "gflow_cli.cli_image.run_with_handlers", lambda fn, **_kwargs: asyncio.run(fn())
    )
    result = CliRunner().invoke(
        main,
        ["image", "upscale", _FLOW_PROJECT_ID, "--scale", "2k", "--project", _FLOW_PROJECT_ID],
    )

    assert result.exit_code == 0, result.output
    assert calls == [_FLOW_PROJECT_ID]


def test_flow_payload_check_returns_nothing_and_lives_in_provider_media(catalog: Path) -> None:
    from gflow_cli.services import media_recovery
    from gflow_cli.services.provider_media import validate_payload_provider_media

    assert validate_payload_provider_media({"refs": ["flow-media-id"]}, "i2i") is None
    assert not hasattr(media_recovery, "validate_payload_provider_media")


def test_data_download_of_a_cloud_stored_gemini_image_names_its_uri(
    catalog: Path, tmp_path: Path
) -> None:
    """A cloud copy is the recovery route; generating again would bill a second image."""
    from gflow_cli.cli import main

    uri = "gs://bucket/images/gemini.png"
    with DataStore.open(catalog) as store:
        DataRepository(store).upsert_local_file(
            LocalFileRecord(
                id="gemini-cloud-file",
                profile_name="gemini.api",
                asset_id="gemini-asset",
                path=None,
                media_type="image/png",
                bytes=None,
                sha256=None,
                storage_provider="gcs",
                cloud_uri=uri,
            )
        )

    result = CliRunner().invoke(
        main, ["data", "download", _GEMINI_MEDIA_ID, "--out", str(tmp_path / "o"), "--json"]
    )

    assert result.exit_code == 11, result.output
    assert uri in result.output
    assert "generate it again" not in result.output


def test_instructions_add_refuses_gemini_id_as_a_typed_error(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import cli_instructions
    from gflow_cli.cli import main

    built = _forbid_flow_client(monkeypatch, "gflow_cli.cli_instructions.FlowApiClient")
    monkeypatch.setattr(
        cli_instructions, "_prepare", lambda _profile: pytest.fail("profile setup ran")
    )
    argv = ["instructions", "add", "T", "--text", "x", "--project", "p", "--ref", _GEMINI_MEDIA_ID]

    result = CliRunner().invoke(main, argv)

    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 11, result.output
    assert "Gemini API provider" in " ".join(result.output.split())
    assert "Traceback" not in result.output
    assert built == []


def _forbid_flow_client(monkeypatch: pytest.MonkeyPatch, target: str) -> list[object]:
    built: list[object] = []

    def construct(*args: object, **_kwargs: object) -> None:
        built.append(args)
        raise AssertionError("Flow client was built")

    monkeypatch.setattr(target, construct)
    return built


def test_instructions_apply_refuses_a_later_gemini_ref_before_any_upload(
    catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import cli_instructions
    from gflow_cli.cli import main

    built = _forbid_flow_client(monkeypatch, "gflow_cli.cli_instructions.FlowApiClient")
    monkeypatch.setattr(
        cli_instructions, "_prepare", lambda _profile: pytest.fail("profile setup ran")
    )
    local = tmp_path / "mood.png"
    local.write_bytes(b"png")
    brief = tmp_path / "brief.json"
    brief.write_text(
        json.dumps(
            [
                {"title": "A", "text": "x", "ref": [str(local)]},
                {"title": "B", "text": "y", "ref": [_GEMINI_MEDIA_ID]},
            ]
        )
    )

    result = CliRunner().invoke(main, ["instructions", "apply", str(brief), "--project", "p"])

    assert result.exit_code == 11, result.output
    assert "Gemini API provider" in " ".join(result.output.split())
    assert "Traceback" not in result.output
    assert built == []


@pytest.mark.parametrize("tool", ["add", "apply"])
@pytest.mark.asyncio
async def test_mcp_instructions_refuse_gemini_ref_before_client(
    catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    from gflow_cli.mcp import tools

    built = _forbid_flow_client(monkeypatch, "gflow_cli.mcp.tools.FlowApiClient")
    monkeypatch.setattr(tools, "_resolve_and_validate_profile", lambda _profile: "flow")
    local = tmp_path / "mood.png"
    local.write_bytes(b"png")

    if tool == "add":
        result = await tools.gflow_instructions_add(
            project=_FLOW_PROJECT_ID,
            title="T",
            text="x",
            refs=[str(local), _GEMINI_MEDIA_ID],
        )
    else:
        result = await tools.gflow_instructions_apply(
            project=_FLOW_PROJECT_ID,
            cards=[
                {"title": "A", "text": "x", "ref": [str(local)]},
                {"title": "B", "text": "y", "ref": [_GEMINI_MEDIA_ID]},
            ],
        )

    assert result["status"] == "error"
    assert "Gemini API" in result["error"]["detail"]
    assert result["error"]["type"].endswith("/errors/configuration"), result
    assert built == []


_MOVIE_WITH_LATE_GEMINI_REF = f"""title = "t"
project = "p"

[[scenes]]
id = "s1"
action = "a"

[[scenes]]
id = "s2"
action = "b"

[[scenes.instructions.card]]
title = "Look"
text = "x"
ref = ["{_GEMINI_MEDIA_ID}"]
"""


@pytest.fixture
def movie_world(catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """A host that serves cards, so only the Gemini check can stop the run before Flow."""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "labs.google")
    reset_settings()
    return _forbid_flow_client(monkeypatch, "gflow_cli.services.movie_run.FlowApiClient")


@pytest.mark.parametrize("extra", [[], ["--dry-run"]])
def test_movie_run_refuses_a_gemini_ref_in_the_last_scene(
    movie_world: list[object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    from gflow_cli import cli_movie
    from gflow_cli.cli import main

    monkeypatch.setattr(cli_movie, "_resolve_profile", lambda _profile: "flow")
    monkeypatch.setattr(cli_movie, "_make_provider_dir", lambda _profile: tmp_path)
    manifest = tmp_path / "movie.toml"
    manifest.write_text(_MOVIE_WITH_LATE_GEMINI_REF, encoding="utf-8")

    result = CliRunner().invoke(main, ["movie", "run", str(manifest), *extra])

    assert result.exit_code == 11, result.output
    output = " ".join(result.output.split())
    assert "Gemini API provider" in output
    assert "--provider gemini" in output  # the typed handler shows the remediation hint
    assert "Manifest error" not in output
    assert "Traceback" not in result.output
    assert movie_world == []


@pytest.mark.asyncio
async def test_mcp_movie_run_refuses_a_gemini_ref_in_the_last_scene(
    movie_world: list[object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp import movie_tools, tools

    monkeypatch.setattr(tools, "_resolve_and_validate_profile", lambda _profile: "flow")

    result = await movie_tools.gflow_movie_run(
        manifest_toml=_MOVIE_WITH_LATE_GEMINI_REF, run_id="gem", max_credits=10
    )

    assert result["status"] == "error", result
    assert "Gemini API" in result["error"]["detail"], result
    assert result["error"]["type"].endswith("/errors/configuration"), result
    assert movie_world == []
    run = tmp_path / "out" / "movies" / "gem"
    assert not (run / "movie.toml").exists()
    assert not list(run.glob("*.pending"))


@pytest.mark.asyncio
async def test_queued_movie_run_rechecks_gemini_refs(
    movie_world: list[object], tmp_path: Path
) -> None:
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.services.movie_run import run_manifest

    manifest = tmp_path / "movie.toml"
    manifest.write_text(_MOVIE_WITH_LATE_GEMINI_REF, encoding="utf-8")

    with pytest.raises(ConfigurationError, match="Gemini API"):
        await run_manifest(
            manifest,
            out_dir=tmp_path / "out",
            profile_name="flow",
            profile_dir=tmp_path,
            max_credits=10,
            fail_fast=False,
            owner="test",
        )

    assert movie_world == []


@pytest.mark.asyncio
async def test_a_copy_the_catalog_cannot_record_is_still_delivered(
    catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services import media_recovery

    image = tmp_path / "gemini.jpg"
    image.write_bytes(b"local image bytes")
    with DataStore.open(catalog) as store:
        repo = DataRepository(store)
        asset = repo.get_asset_by_flow_media_id("gemini.api", _GEMINI_MEDIA_ID)
        assert asset is not None
        repo.upsert_local_file(
            LocalFileRecord(
                id="gemini-local-unrecorded",
                profile_name="gemini.api",
                asset_id=asset.id,
                path=image,
                media_type="image/jpeg",
                bytes=image.stat().st_size,
                sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
            )
        )

    def locked(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("database is locked")

    monkeypatch.setattr(DataRepository, "upsert_local_file", locked)
    result = await media_recovery.download_media(
        media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=tmp_path / "downloads"
    )
    assert result.path.read_bytes() == b"local image bytes"


@pytest.mark.asyncio
async def test_a_copy_into_a_directory_named_like_the_file_reports_the_file(
    catalog: Path, tmp_path: Path
) -> None:
    from gflow_cli.services import media_recovery

    image = tmp_path / "gemini.jpg"
    image.write_bytes(b"\xff\xd8\xff local image bytes")
    with DataStore.open(catalog) as store:
        repo = DataRepository(store)
        asset = repo.get_asset_by_flow_media_id("gemini.api", _GEMINI_MEDIA_ID)
        assert asset is not None
        repo.upsert_local_file(
            LocalFileRecord(
                id="gemini-local-into-dir",
                profile_name="gemini.api",
                asset_id=asset.id,
                path=image,
                media_type="image/jpeg",
                bytes=image.stat().st_size,
                sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
            )
        )
    out = tmp_path / "dl"
    (out / f"{_GEMINI_MEDIA_ID}.jpg").mkdir(parents=True)

    result = await media_recovery.download_media(
        media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=out
    )

    assert result.path.is_file()


def _stored_gemini_image(catalog: Path, tmp_path: Path) -> Path:
    image = tmp_path / "gemini.jpg"
    image.write_bytes(b"local image bytes")
    with DataStore.open(catalog) as store:
        repo = DataRepository(store)
        asset = repo.get_asset_by_flow_media_id("gemini.api", _GEMINI_MEDIA_ID)
        assert asset is not None
        repo.upsert_local_file(
            LocalFileRecord(
                id="gemini-local-guard",
                profile_name="gemini.api",
                asset_id=asset.id,
                path=image,
                media_type="image/jpeg",
                bytes=image.stat().st_size,
                sha256=hashlib.sha256(image.read_bytes()).hexdigest(),
            )
        )
    return image


@pytest.mark.asyncio
async def test_gemini_copy_never_writes_through_a_symlink(catalog: Path, tmp_path: Path) -> None:
    from gflow_cli.errors import GFlowError
    from gflow_cli.services.media_recovery import download_media

    _stored_gemini_image(catalog, tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"keep")
    output = tmp_path / "downloads"
    output.mkdir()
    try:
        (output / f"{_GEMINI_MEDIA_ID}.jpg").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are not permitted here")
    with pytest.raises(GFlowError) as caught:
        await download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=output)
    assert (caught.value.charged, outside.read_bytes()) == ("no", b"keep")


@pytest.mark.asyncio
async def test_gemini_copy_that_cannot_be_read_back_is_uncharged(
    catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.errors import GFlowError
    from gflow_cli.services import media_recovery

    _stored_gemini_image(catalog, tmp_path)
    monkeypatch.setattr(media_recovery.shutil, "copy2", lambda _s, _t: tmp_path / "vanished.jpg")
    with pytest.raises(GFlowError) as caught:
        await media_recovery.download_media(
            media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=tmp_path / "downloads"
        )
    assert caught.value.charged == "no"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["link_to_directory", "link_loop", "link_inside_directory"])
async def test_gemini_copy_never_writes_through_a_link_at_the_target(
    catalog: Path, tmp_path: Path, kind: str
) -> None:
    from gflow_cli.errors import GFlowError
    from gflow_cli.services.media_recovery import download_media

    image = _stored_gemini_image(catalog, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / image.name).write_bytes(b"keep")
    target = tmp_path / "downloads" / f"{_GEMINI_MEDIA_ID}.jpg"
    target.parent.mkdir()
    try:
        if kind == "link_inside_directory":
            target.mkdir()
            (target / image.name).symlink_to(outside / image.name)
        else:
            target.symlink_to(
                outside if kind == "link_to_directory" else target, target_is_directory=True
            )
    except OSError:
        pytest.skip("symlinks are not permitted here")
    with pytest.raises(GFlowError) as caught:
        await download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=target.parent)
    assert (caught.value.charged, (outside / image.name).read_bytes()) == ("no", b"keep")
    assert caught.value.next_action == "fix_input"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["to_directory", "dangling", "dangling_inside_directory"])
async def test_gemini_copy_never_writes_through_a_junction(
    catalog: Path, tmp_path: Path, kind: str
) -> None:
    """A Windows junction is not a symbolic link to ``is_symlink``."""
    _winapi = pytest.importorskip("_winapi")
    from gflow_cli.errors import GFlowError
    from gflow_cli.services.media_recovery import download_media

    image = _stored_gemini_image(catalog, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / image.name).write_bytes(b"keep")
    target = tmp_path / "downloads" / f"{_GEMINI_MEDIA_ID}.jpg"
    target.parent.mkdir()
    link = target
    if kind == "dangling_inside_directory":
        target.mkdir()
        link = target / image.name
    destination = outside if kind == "to_directory" else tmp_path / "missing"
    destination.mkdir(exist_ok=True)
    _winapi.CreateJunction(str(destination), str(link))
    if kind != "to_directory":
        destination.rmdir()
    with pytest.raises(GFlowError) as caught:
        await download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=target.parent)
    assert (caught.value.charged, caught.value.next_action) == ("no", "fix_input")
    assert (outside / image.name).read_bytes() == b"keep"
    assert kind == "to_directory" or not destination.exists()


@pytest.mark.asyncio
async def test_gemini_copy_refuses_a_link_that_is_symlink_does_not_report(
    catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The junction case on every platform: only resolving the target can see it."""
    from gflow_cli.errors import GFlowError
    from gflow_cli.services.media_recovery import download_media

    _stored_gemini_image(catalog, tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"keep")
    output = tmp_path / "downloads"
    output.mkdir()
    try:
        (output / f"{_GEMINI_MEDIA_ID}.jpg").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are not permitted here")
    monkeypatch.setattr(Path, "is_symlink", lambda _self: False)
    with pytest.raises(GFlowError) as caught:
        await download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=output)
    assert (caught.value.charged, outside.read_bytes()) == ("no", b"keep")


@pytest.mark.asyncio
async def test_a_stored_gemini_image_that_vanishes_is_uncharged(
    catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.errors import GFlowError
    from gflow_cli.services import media_recovery

    _stored_gemini_image(catalog, tmp_path)
    monkeypatch.setattr(media_recovery, "verified_local_path", lambda _f: tmp_path / "vanished.jpg")
    with pytest.raises(GFlowError) as caught:
        await media_recovery.download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=None)
    assert caught.value.charged == "no"


@pytest.mark.asyncio
async def test_gemini_copy_into_directory_then_rerun_as_sole_source_avoids_same_file_error(
    catalog: Path, tmp_path: Path
) -> None:
    """When a nested `<media_id>.<ext>/<file>` copy becomes the only verified source, re-running
    `download_media` into the same directory succeeds without hitting `SameFileError` (#2073)."""
    from gflow_cli.services.media_recovery import download_media

    image = _stored_gemini_image(catalog, tmp_path)
    expected_bytes = image.read_bytes()
    out_dir = tmp_path / "downloads"
    dir_target = out_dir / f"{_GEMINI_MEDIA_ID}.jpg"
    dir_target.mkdir(parents=True)

    first = await download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=out_dir)
    expected_nested = dir_target / image.name
    assert first.path == expected_nested
    assert first.bytes == len(expected_bytes)

    # Drop the original source so the nested copy is the only verified source on disk.
    image.unlink()
    second = await download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=out_dir)
    assert second.path == expected_nested
    assert second.bytes == len(expected_bytes)
    assert expected_nested.read_bytes() == expected_bytes


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["target_link", "link_inside_dir"])
async def test_gemini_copy_accepts_symlink_pointing_to_stored_image(
    catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A symlink pointing directly to the stored image already satisfies the target (#2073)."""
    from gflow_cli.services import media_recovery

    image = _stored_gemini_image(catalog, tmp_path)
    expected_bytes = image.read_bytes()
    output = tmp_path / "downloads"
    output.mkdir()
    target = output / f"{_GEMINI_MEDIA_ID}.jpg"
    try:
        if kind == "link_inside_dir":
            target.mkdir()
            link = target / image.name
        else:
            link = target
        link.symlink_to(image)
    except OSError:
        pytest.skip("symlinks are not permitted here")

    def _forbid_copy(_src: Path, _dst: Path) -> Path:
        raise AssertionError("shutil.copy2 should not run when target already resolves to source")

    monkeypatch.setattr(media_recovery.shutil, "copy2", _forbid_copy)
    outcome = await media_recovery.download_media(
        media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=output
    )
    assert outcome.path == link
    assert outcome.bytes == len(expected_bytes)
    assert image.read_bytes() == expected_bytes


@pytest.mark.asyncio
async def test_gemini_copy_accepts_hard_link_to_stored_image(catalog: Path, tmp_path: Path) -> None:
    """A hard link to the stored image is the same file: copy2 would raise SameFileError (#2073)."""
    import os

    from gflow_cli.services import media_recovery

    image = _stored_gemini_image(catalog, tmp_path)
    output = tmp_path / "downloads"
    output.mkdir()
    link = output / f"{_GEMINI_MEDIA_ID}.jpg"
    try:
        os.link(image, link)
    except OSError:
        pytest.skip("hard links are not permitted here")

    outcome = await media_recovery.download_media(
        media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=output
    )
    assert outcome.path == link
    assert outcome.bytes == image.stat().st_size


@pytest.mark.asyncio
async def test_gemini_copy_refuses_nested_directory_at_written_path(
    catalog: Path, tmp_path: Path
) -> None:
    """If `<media_id>.<ext>/<filename>` is itself a directory, refuse before `shutil.copy2`."""
    from gflow_cli.errors import GFlowError
    from gflow_cli.services.media_recovery import download_media

    image = _stored_gemini_image(catalog, tmp_path)
    out_dir = tmp_path / "downloads"
    nested_dir = out_dir / f"{_GEMINI_MEDIA_ID}.jpg" / image.name
    nested_dir.mkdir(parents=True)
    with pytest.raises(GFlowError) as caught:
        await download_media(media_id=_GEMINI_MEDIA_ID, profile=None, out_dir=out_dir)
    assert (caught.value.charged, caught.value.next_action) == ("no", "fix_input")
    assert not (nested_dir / image.name).exists()
