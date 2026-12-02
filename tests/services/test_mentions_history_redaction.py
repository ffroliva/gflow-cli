"""A character name must not reach operation history when prompts are redacted (#1661).

Flow's ``@`` picker needs the exact display name, so ``@Name`` resolution keeps the real
name on the request. The recorder is where redaction applies: with
``history_prompts=redacted`` no stored row may carry the name, whatever put it on the
request — a resolved ``@Name``, the by-name image fallback, or an explicit
``--reference-entity-name``. The entity id stays, so provenance survives.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import structlog

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import GeneratedImage, ProjectInfo
from gflow_cli.api.image import Aspect, GenerateImageRequest, Model
from gflow_cli.api.transports._mc_mention import _require_named_media_chip
from gflow_cli.api.transports.migrated_character import parse_project_read
from gflow_cli.api.video import Aspect as VideoAspect
from gflow_cli.api.video import GenerateVideoRequest, Mode, VideoStarted
from gflow_cli.config import Settings, get_settings
from gflow_cli.data.models import OperationKind
from gflow_cli.data.recorder import OperationRecorder, record_failed_operation_safe
from gflow_cli.data.redaction import PromptMode
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    ConfigurationError,
    GFlowError,
    MentionIndexUnavailableError,
    ReferenceNotFoundError,
    WireFormatError,
)
from gflow_cli.services.mentions import resolve_and_apply

_NAME = "Zephyrine"
_ENTITY = "00000000-0000-4000-8000-0000000000aa"
_PROJECT = "proj-redact"

Source = Literal["catalog", "fallback", "explicit"]


@pytest.mark.parametrize("mode", ["store", "redacted"])
@pytest.mark.parametrize(
    "error",
    [
        ConfigurationError("Unknown mention '@雪狐'. Available assets: Zephyrine, Blue Heron"),
        ConfigurationError("Ambiguous mention of 'Blue Heron': candidates: Zephyrine, 雪狐"),
        ConfigurationError("@Blue Heron has no reference images"),
        ReferenceNotFoundError(
            "Character mention '@雪狐' was not found in this project's catalog."
        ),
        ReferenceNotFoundError(
            "migrated host: 'Blue Heron' did not attach; the picker offered: 雪狐"
        ),
        MentionIndexUnavailableError("Available characters: Zephyrine, 雪狐"),
        WireFormatError("Blue Heron"),  # Free text can consist solely of an unquoted name.
    ],
)
def test_failed_mention_detail_in_history(
    tmp_path: Path, mode: PromptMode, error: GFlowError
) -> None:
    _check_failed_mention_history(tmp_path, mode, error)


@pytest.mark.parametrize("mode", ["store", "redacted"])
def test_picker_mismatch_detail_in_history(tmp_path: Path, mode: PromptMode) -> None:
    with pytest.raises(ReferenceNotFoundError, match="Blue Heron") as mismatch:
        _require_named_media_chip({"reference_type": "media", "text": "Zephyrine"}, "Blue Heron")
    _check_failed_mention_history(tmp_path, mode, mismatch.value)


def _check_failed_mention_history(tmp_path: Path, mode: PromptMode, error: GFlowError) -> None:
    detail = error.detail
    request = GenerateImageRequest(prompt="@雪狐 walks", reference_entity_names=("Zephyrine",))
    with DataStore.open(tmp_path / "gflow.db") as store:
        record_failed_operation_safe(
            OperationRecorder(DataRepository(store), prompt_mode=mode),
            logger=structlog.get_logger(),
            profile_name="default",
            profile_dir=tmp_path / "profile",
            command="image t2i",
            mode=OperationKind.T2I,
            exc=error,
            request=request,
        )
        (row,) = store.conn.execute("SELECT * FROM operations WHERE status='failed'")
        assert row["error_type"] == error.problem_type.rsplit("/", 1)[-1]
        if mode == "redacted":
            assert row["error_detail"] == "sha256:" + hashlib.sha256(detail.encode()).hexdigest()
            dump = "\n".join(store.conn.iterdump())
            for name in ("Zephyrine", "Blue Heron", "雪狐"):
                assert name not in dump
                assert name not in str(json.loads(row["metadata_json"] or "{}"))
        else:
            assert row["error_detail"] == detail
            assert row["prompt"] == request.prompt
        assert error.to_problem_details()["detail"] == detail


def _client(tmp_path: Path) -> FlowApiClient:
    client = FlowApiClient(
        profile_dir=tmp_path / "prof", settings=Settings(flow_host="flow.google.com")
    )
    client._page = MagicMock()  # noqa: SLF001
    client._get_json = AsyncMock(  # type: ignore[method-assign]
        side_effect=WireFormatError(detail="labs route refused", status=401)
    )
    return client


def _project_read() -> Any:
    row = [_PROJECT, _ENTITY, None, [1, _NAME, [[["wf-1"]]], None, False]]
    return parse_project_read([None, None, None, None, None, [row]], project_id=_PROJECT)


async def _request(tmp_path: Path, source: Source, *, video: bool) -> Any:
    if source == "explicit":
        common: dict[str, Any] = {
            "prompt": "walks through rain",
            "reference_entities": (_ENTITY,),
            "reference_entity_names": (_NAME,),
        }
        if video:
            return GenerateVideoRequest(mode=Mode.R2V, aspect=VideoAspect.PORTRAIT, **common)
        return GenerateImageRequest(aspect=Aspect.PORTRAIT, model=Model.NARWHAL, **common)

    prompt = f"@{_NAME} walks through rain"
    look = tmp_path / "look.png"
    look.write_bytes(b"png")
    # r2v needs a --ref or --reference-entity before a prompt mention is looked up (#1213).
    req: Any = (
        GenerateVideoRequest(
            prompt=prompt, mode=Mode.R2V, aspect=VideoAspect.PORTRAIT, reference_images=(look,)
        )
        if video
        else GenerateImageRequest(prompt=prompt, aspect=Aspect.PORTRAIT, model=Model.NARWHAL)
    )
    read = (
        AsyncMock(return_value=_project_read())
        if source == "catalog"
        else AsyncMock(side_effect=WireFormatError(detail="catalog read failed", status=500))
    )
    with patch("gflow_cli.api.transports.migrated_character.read_project", new=read):
        out = await resolve_and_apply(
            _client(tmp_path),
            req,
            path="video" if video else "image",
            project_id=_PROJECT,
            tool_specs=(),
        )
    # Flow's picker is typed the real name, never a hash of it.
    assert out.reference_entity_names == (_NAME,)
    return out


def _image() -> GeneratedImage:
    return GeneratedImage(
        media_name="media-1",
        workflow_id="workflow-1",
        seed=1,
        prompt="expanded",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url="https://flow-content.google/path?Signature=abc",
        dimensions=(1024, 1792),
        media_generation_id="generation-1",
        display_name="caption",
    )


def _record_all(
    tmp_path: Path, mode: Literal["store", "redacted"], image: Any, video: Any
) -> dict[tuple[str, str], dict[str, Any]]:
    """Write the generation rows the CLI writes and read their operation metadata."""
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode=mode)
        common = {"profile_name": "default", "profile_dir": tmp_path / "profile_default"}
        recorder.record_generated_images(
            **common,
            project=ProjectInfo(project_id=_PROJECT, title="t"),
            request=image,
            images=[_image()],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
        recorder.record_started_video(
            **common,
            request=video,
            started=VideoStarted(
                media_id="media-video-1", project_id=_PROJECT, flow_operation_id="op-1"
            ),
        )
        recorder.record_failed_operation(
            **common,
            command="image t2i",
            mode=OperationKind.T2I,
            exc=WireFormatError(detail="late failure"),
            request=image,
            flow_project_id=_PROJECT,
        )
        rows = store.conn.execute("SELECT mode, status, metadata_json FROM operations").fetchall()
        assert len(rows) == 3
        return {
            (row["mode"], row["status"]): json.loads(row["metadata_json"] or "{}") for row in rows
        }


@pytest.mark.parametrize("source", ["catalog", "fallback", "explicit"])
async def test_redacted_history_never_stores_the_character_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: Source
) -> None:
    monkeypatch.setattr(get_settings(), "history_prompts", "redacted")
    image = await _request(tmp_path, source, video=False)
    video = await _request(tmp_path, "explicit" if source == "fallback" else source, video=True)

    metas = _record_all(tmp_path, "redacted", image, video)

    with DataStore.open(tmp_path / "gflow.db") as store:
        assert _NAME not in "\n".join(store.conn.iterdump())  # no column holds the name
    assert set(metas) == {("t2i", "succeeded"), ("r2v", "started"), ("t2i", "failed")}
    for (mode, _), meta in metas.items():
        assert "entity_names" not in meta
        expected_ids = [] if source == "fallback" and mode == "t2i" else [_ENTITY]
        assert meta.get("entity_ids", []) == expected_ids


async def test_stored_history_keeps_the_character_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "history_prompts", "store")
    image = await _request(tmp_path, "catalog", video=False)
    video = await _request(tmp_path, "catalog", video=True)

    metas = _record_all(tmp_path, "store", image, video)

    assert all(meta["entity_names"] == [_NAME] for meta in metas.values())
    assert all(meta["entity_ids"] == [_ENTITY] for meta in metas.values())
