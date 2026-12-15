"""Tests for #1938 character read-back repair and incomplete-slot warnings."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gflow_cli.api.character import Character, CharacterCreateResult, CharacterImageRequest
from gflow_cli.api.image import describe_result_warning
from gflow_cli.api.transports.migrated_character import CreatedCharacter
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.mcp import character_tools
from gflow_cli.mcp import tools as mcp_tools
from gflow_cli.services.character_create import (
    character_create,
    character_create_from_files,
    character_create_from_prompts,
)
from gflow_cli.services.image_usage import collect_image_usage

_PROJECT = "proj-1938"
_ENTITY = "ent-1938"


def _recorder(tmp_path: Path) -> tuple[DataStore, OperationRecorder]:
    store = DataStore.open(tmp_path / "gflow.db")
    recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
    return store, recorder


@pytest.mark.asyncio
async def test_character_create_emits_download_failed_warning(
    tmp_path: Path,
) -> None:
    """If a generated slot cannot be downloaded locally, record a warning (#1938)."""
    store, recorder = _recorder(tmp_path)
    try:
        client = MagicMock()
        client.create_entity = AsyncMock(return_value=_ENTITY)
        client.generate_character_image = AsyncMock(
            return_value=("wf-face-1", "media-face-1", None)
        )
        client.commit_workflow = AsyncMock(return_value=None)
        client.patch_entity = AsyncMock(return_value=None)

        result = await character_create(
            client,
            recorder,
            profile_name="default",
            profile_dir=tmp_path,
            project_id=_PROJECT,
            name="Aria",
            face=CharacterImageRequest(prompt="close-up portrait"),
        )

        assert result.primary_media_ids == ("media-face-1",)
        assert result.image_paths == (None,)
        assert len(result.warnings) == 1
        assert result.warnings[0]["type"] == "character_image_download_failed"
        assert result.warnings[0]["media_id"] == "media-face-1"
        assert "gflow download" not in result.warnings[0]["message"]
        rendered = describe_result_warning(result.warnings[0])
        assert rendered == f"Warning: {result.warnings[0]['message']}"
        assert "None bytes" not in rendered
        (asset_model,) = store.conn.execute(
            "SELECT model FROM assets WHERE flow_media_id = 'media-face-1'"
        ).fetchone()
        assert asset_model == "NARWHAL"
        usage = collect_image_usage(profile="default", db_path=tmp_path / "gflow.db")
        assert [(w["pool"], w["images"]) for w in usage["windows"]] == [
            ("Nano Banana 2.1 & 2 Lite", 1),
        ]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_character_create_from_files_repairs_empty_media_ids_and_persists(
    tmp_path: Path,
) -> None:
    """Empty editor media_ids are repaired from thumbnail + workflow read-back (#1938)."""
    store, recorder = _recorder(tmp_path)
    try:
        portrait = tmp_path / "face.png"
        body = tmp_path / "body.png"
        portrait.write_bytes(b"png-face")
        body.write_bytes(b"png-body")

        client = MagicMock()
        client.create_character_from_files = AsyncMock(
            return_value=CreatedCharacter(
                entity_id=_ENTITY,
                workflow_ids=("wf-0", "wf-1"),
                media_ids=(),
            )
        )
        client.get_character = AsyncMock(
            return_value=Character(
                entity_id=_ENTITY,
                display_name="Aria",
                project_id=_PROJECT,
                workflow_ids=("wf-0", "wf-1"),
                voice=None,
                personality=None,
                thumbnail_media_id="media-0",
            )
        )
        client.workflow_primary_media_id = AsyncMock(return_value="media-1")

        result = await character_create_from_files(
            client,
            recorder,
            profile_name="default",
            profile_dir=tmp_path,
            project_id=_PROJECT,
            name="Aria",
            portrait=portrait,
            body=body,
        )

        assert result.primary_media_ids == ("media-0", "media-1")
        assert result.warnings == ()

        (raw_meta,) = store.conn.execute(
            "SELECT metadata_json FROM operations WHERE mode = 'character'"
        ).fetchone()
        meta = json.loads(raw_meta)
        assert meta["primary_media_ids"] == ["media-0", "media-1"]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_character_create_from_prompts_warns_when_slot_media_remains_unread(
    tmp_path: Path,
) -> None:
    """Unread editor slot media emits a warning instead of silent success (#1938)."""
    store, recorder = _recorder(tmp_path)
    try:
        client = MagicMock()
        client.create_character_from_prompts = AsyncMock(
            return_value=CreatedCharacter(
                entity_id=_ENTITY,
                workflow_ids=("wf-0",),
                media_ids=(),
            )
        )
        client.get_character = AsyncMock(
            return_value=Character(
                entity_id=_ENTITY,
                display_name="Aria",
                project_id=_PROJECT,
                workflow_ids=("wf-0",),
                voice=None,
                personality=None,
                thumbnail_media_id=None,
            )
        )
        client.workflow_primary_media_id = AsyncMock(return_value=None)

        result = await character_create_from_prompts(
            client,
            recorder,
            profile_name="default",
            profile_dir=tmp_path,
            project_id=_PROJECT,
            name="Aria",
            face_prompt="studio portrait",
        )

        assert result.primary_media_ids == ("",)
        assert result.image_paths == ()
        assert len(result.warnings) == 1
        assert result.warnings[0]["type"] == "character_media_unread"
        assert result.warnings[0]["workflow_id"] == "wf-0"
    finally:
        store.close()


@pytest.mark.asyncio
async def test_character_create_from_prompts_repairs_empty_media_ids_and_counts_usage(
    tmp_path: Path,
) -> None:
    """Repaired prompt character media ids record assets + observed models and count in usage."""
    store, recorder = _recorder(tmp_path)
    try:
        client = MagicMock()
        client.create_character_from_prompts = AsyncMock(
            return_value=CreatedCharacter(
                entity_id=_ENTITY,
                workflow_ids=("wf-0", "wf-1"),
                media_ids=(),
                models=("NARWHAL", "GEM_PIX_2"),
            )
        )
        client.get_character = AsyncMock(
            return_value=Character(
                entity_id=_ENTITY,
                display_name="Aria",
                project_id=_PROJECT,
                workflow_ids=("wf-0", "wf-1"),
                voice=None,
                personality=None,
                thumbnail_media_id="media-0",
            )
        )
        client.workflow_primary_media_id = AsyncMock(return_value="media-1")

        result = await character_create_from_prompts(
            client,
            recorder,
            profile_name="default",
            profile_dir=tmp_path,
            project_id=_PROJECT,
            name="Aria",
            face_prompt="studio portrait",
            body_prompt="red coat",
        )

        assert result.primary_media_ids == ("media-0", "media-1")
        usage = collect_image_usage(profile="default", db_path=tmp_path / "gflow.db")
        assert [(w["pool"], w["images"]) for w in usage["windows"]] == [
            ("Nano Banana 2.1 & 2 Lite", 1),
            ("Nano Banana Pro", 1),
        ]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_mcp_character_create_exposes_warnings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """gflow_character_create MCP payload includes non-empty warnings (#1938)."""

    async def always_allow() -> bool:
        return True

    monkeypatch.setattr(mcp_tools._rate_limiter, "acquire", always_allow)  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(mcp_tools, "_resolve_and_validate_profile", lambda _p: "default")

    def _client_ctx() -> Any:
        ctx = AsyncMock()
        ctx.__aenter__.return_value = AsyncMock()
        ctx.__aexit__.return_value = False
        return ctx

    warn = {
        "type": "character_media_unread",
        "slot": "face",
        "workflow_id": "wf-0",
        "message": "media id unread",
    }
    service = AsyncMock(
        return_value=CharacterCreateResult(
            entity_id=_ENTITY,
            project_id=_PROJECT,
            workflow_ids=("wf-0",),
            primary_media_ids=("media-0",),
            name="Aria",
            voice=None,
            image_paths=(),
            generated_new=False,
            warnings=(warn,),
        )
    )

    portrait = tmp_path / "face.png"
    portrait.write_bytes(b"png")

    with (
        patch.object(character_tools, "FlowApiClient", return_value=_client_ctx()),
        patch.object(character_tools, "character_create_from_files", service),
        patch.object(character_tools.OperationRecorder, "open", return_value=MagicMock()),
    ):
        payload = await character_tools.gflow_character_create(
            project=_PROJECT,
            name="Aria",
            image=str(portrait),
        )

    assert payload["warnings"] == [warn]


@pytest.mark.asyncio
async def test_editor_create_persists_entity_before_repair_cancellation(
    tmp_path: Path,
) -> None:
    """Cancellation during post-create repair must not drop the cataloged entity (#1938)."""
    store, recorder = _recorder(tmp_path)
    try:
        portrait = tmp_path / "face.png"
        portrait.write_bytes(b"png")

        client = MagicMock()
        client.create_character_from_files = AsyncMock(
            return_value=CreatedCharacter(
                entity_id=_ENTITY,
                workflow_ids=("wf-0",),
                media_ids=(),
            )
        )
        client.get_character = AsyncMock(side_effect=asyncio.CancelledError())

        with pytest.raises(asyncio.CancelledError):
            await character_create_from_files(
                client,
                recorder,
                profile_name="default",
                profile_dir=tmp_path,
                project_id=_PROJECT,
                name="Aria",
                portrait=portrait,
            )

        row = store.conn.execute(
            "SELECT status, flow_operation_id FROM operations WHERE mode = 'character'"
        ).fetchone()
        assert row is not None
        assert row["status"] == "succeeded"
        assert row["flow_operation_id"] == _ENTITY
    finally:
        store.close()


@pytest.mark.asyncio
async def test_saga_resume_preserves_face_download_failed_warning(
    tmp_path: Path,
) -> None:
    """If face binds cleanly, its download fails, and body crashes, resume still warns (#1938)."""
    store, recorder = _recorder(tmp_path)
    try:
        client1 = MagicMock()
        client1.create_entity = AsyncMock(return_value=_ENTITY)
        client1.generate_character_image = AsyncMock(
            side_effect=[
                ("wf-face", "media-face", None),
                RuntimeError("transient body crash"),
            ]
        )
        client1.commit_workflow = AsyncMock(return_value=None)

        with pytest.raises(RuntimeError, match="transient body crash"):
            await character_create(
                client1,
                recorder,
                profile_name="default",
                profile_dir=tmp_path,
                project_id=_PROJECT,
                name="Aria",
                face=CharacterImageRequest(prompt="face"),
                body=CharacterImageRequest(prompt="body"),
            )

        body_path = tmp_path / "body.png"
        body_path.write_bytes(b"png")
        client2 = MagicMock()
        client2.generate_character_image = AsyncMock(
            return_value=("wf-body", "media-body", body_path)
        )
        client2.commit_workflow = AsyncMock(return_value=None)
        client2.patch_entity = AsyncMock(return_value=None)

        resumed = await character_create(
            client2,
            recorder,
            profile_name="default",
            profile_dir=tmp_path,
            project_id=_PROJECT,
            name="Aria",
            face=CharacterImageRequest(prompt="face"),
            body=CharacterImageRequest(prompt="body"),
        )

        assert resumed.workflow_ids == ("wf-face", "wf-body")
        assert resumed.primary_media_ids == ("media-face", "media-body")
        assert len(resumed.warnings) == 1
        assert resumed.warnings[0]["type"] == "character_image_download_failed"
        assert resumed.warnings[0]["slot"] == "face"
        assert resumed.warnings[0]["media_id"] == "media-face"
    finally:
        store.close()


@pytest.mark.asyncio
async def test_saga_resume_checks_persisted_slot_path_across_dates_and_extensions(
    tmp_path: Path,
) -> None:
    """Saved slot path from another dir/extension produces zero warning on resume (#1938)."""
    store, recorder = _recorder(tmp_path)
    try:
        saved_face = tmp_path / "yesterday_2026-12-11" / "char_slot0.jpg"
        saved_face.parent.mkdir(parents=True)
        saved_face.write_bytes(b"jpg-bytes")

        client1 = MagicMock()
        client1.create_entity = AsyncMock(return_value=_ENTITY)
        client1.generate_character_image = AsyncMock(
            side_effect=[
                ("wf-face", "media-face", saved_face),
                RuntimeError("transient body crash"),
            ]
        )
        client1.commit_workflow = AsyncMock(return_value=None)

        with pytest.raises(RuntimeError, match="transient body crash"):
            await character_create(
                client1,
                recorder,
                profile_name="default",
                profile_dir=tmp_path,
                project_id=_PROJECT,
                name="Aria",
                face=CharacterImageRequest(prompt="face"),
                body=CharacterImageRequest(prompt="body"),
            )

        body_path = tmp_path / "body.png"
        body_path.write_bytes(b"png")
        client2 = MagicMock()
        client2.generate_character_image = AsyncMock(
            return_value=("wf-body", "media-body", body_path)
        )
        client2.commit_workflow = AsyncMock(return_value=None)
        client2.patch_entity = AsyncMock(return_value=None)

        resumed = await character_create(
            client2,
            recorder,
            profile_name="default",
            profile_dir=tmp_path,
            project_id=_PROJECT,
            name="Aria",
            face=CharacterImageRequest(prompt="face"),
            body=CharacterImageRequest(prompt="body"),
        )

        assert resumed.warnings == ()
    finally:
        store.close()


@pytest.mark.asyncio
async def test_saga_resume_preserves_body_download_failure_and_skips_cloud_uri_stat(
    tmp_path: Path,
) -> None:
    """Body failure survives patch crash; cloud URI slot path is not checked via Path.is_file."""
    store, recorder = _recorder(tmp_path)
    try:
        client1 = MagicMock()
        client1.create_entity = AsyncMock(return_value=_ENTITY)
        client1.generate_character_image = AsyncMock(
            side_effect=[
                ("wf-face", "media-face", "gs://bucket/prefix/face.png"),
                ("wf-body", "media-body", None),
            ]
        )
        client1.commit_workflow = AsyncMock(return_value=None)
        client1.patch_entity = AsyncMock(side_effect=RuntimeError("patch 503"))

        with pytest.raises(RuntimeError, match="patch 503"):
            await character_create(
                client1,
                recorder,
                profile_name="default",
                profile_dir=tmp_path,
                project_id=_PROJECT,
                name="Aria",
                face=CharacterImageRequest(prompt="face"),
                body=CharacterImageRequest(prompt="body"),
            )

        client2 = MagicMock()
        client2.patch_entity = AsyncMock(return_value=None)

        resumed = await character_create(
            client2,
            recorder,
            profile_name="default",
            profile_dir=tmp_path,
            project_id=_PROJECT,
            name="Aria",
            face=CharacterImageRequest(prompt="face"),
            body=CharacterImageRequest(prompt="body"),
        )

        assert len(resumed.warnings) == 1
        assert resumed.warnings[0]["type"] == "character_image_download_failed"
        assert resumed.warnings[0]["slot"] == "body"
        assert resumed.warnings[0]["media_id"] == "media-body"
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["deleted", "unreadable"])
async def test_saga_resume_warns_and_completes_when_saved_slot_image_is_gone_or_unreadable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    """A moved file or a PermissionError from is_file never blocks resume (#1938)."""
    store, recorder = _recorder(tmp_path)
    try:
        saved_face = tmp_path / "face.png"
        saved_face.write_bytes(b"png")
        client1 = MagicMock()
        client1.create_entity = AsyncMock(return_value=_ENTITY)
        client1.generate_character_image = AsyncMock(
            return_value=("wf-face", "media-face", saved_face)
        )
        client1.commit_workflow = AsyncMock(return_value=None)
        client1.patch_entity = AsyncMock(side_effect=RuntimeError("patch 503"))
        kwargs: dict[str, Any] = {
            "profile_name": "default",
            "profile_dir": tmp_path,
            "project_id": _PROJECT,
            "name": "Aria",
            "face": CharacterImageRequest(prompt="face"),
        }
        with pytest.raises(RuntimeError, match="patch 503"):
            await character_create(client1, recorder, **kwargs)

        if fault == "deleted":
            saved_face.unlink()
        else:
            real_is_file = Path.is_file

            def _denied(self: Path) -> bool:
                # Only the saved image: coverage and pytest probe files through Path too.
                if self == saved_face:
                    raise PermissionError(13, "Access is denied")
                return real_is_file(self)

            monkeypatch.setattr(Path, "is_file", _denied)
        client2 = MagicMock()
        client2.patch_entity = AsyncMock(return_value=None)

        resumed = await character_create(client2, recorder, **kwargs)

        (warning,) = resumed.warnings
        assert warning["type"] == "character_image_download_failed"
        assert "no local copy is available" in warning["message"]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_saga_resume_registers_the_local_file_of_a_slot_the_first_run_saved(
    tmp_path: Path,
) -> None:
    """A retry completes with a local-file row for the face the crashed run downloaded (#2111)."""
    store, recorder = _recorder(tmp_path)
    try:
        face_path = tmp_path / "face.png"
        face_path.write_bytes(b"face")
        client1 = MagicMock()
        client1.create_entity = AsyncMock(return_value=_ENTITY)
        client1.generate_character_image = AsyncMock(
            side_effect=[("wf-face", "media-face", face_path), RuntimeError("body crash")]
        )
        client1.commit_workflow = AsyncMock(return_value=None)
        request = {
            "profile_name": "default",
            "profile_dir": tmp_path,
            "project_id": _PROJECT,
            "name": "Aria",
            "face": CharacterImageRequest(prompt="face"),
            "body": CharacterImageRequest(prompt="body"),
        }
        with pytest.raises(RuntimeError, match="body crash"):
            await character_create(client1, recorder, **request)

        body_path = tmp_path / "body.png"
        body_path.write_bytes(b"body")
        client2 = MagicMock()
        client2.generate_character_image = AsyncMock(
            return_value=("wf-body", "media-body", body_path)
        )
        client2.commit_workflow = AsyncMock(return_value=None)
        client2.patch_entity = AsyncMock(return_value=None)
        await character_create(client2, recorder, **request)

        registered = {
            Path(r["path"]).name
            for r in store.conn.execute("SELECT path FROM local_files").fetchall()
        }
        assert registered == {"face.png", "body.png"}
    finally:
        store.close()
