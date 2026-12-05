"""#1804: a project Flow saved under another title is reported by every CLI command that makes one.

``image t2i`` already puts ``ProjectInfo.title_warnings()`` under ``warnings``; these pin the
same shape and console line for ``video t2v/i2v/r2v --project-name``, ``video extend`` and
``video edit``, and that a confirmed title adds no ``warnings`` key.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.image import describe_result_warning
from gflow_cli.api.video import VideoResult, VideoStatus
from tests.cli.fakes import FakeVideoRecorder

PROJECT = "11111111-1111-4111-8111-111111111111"
SCENE = "22222222-2222-4222-8222-222222222222"
MEDIA = "33333333-3333-4333-8333-333333333333"


def _kept(requested_kept: bool) -> ProjectInfo:
    """The project the client returns: Flow's own title, flagged when it is not the request."""
    return ProjectInfo(project_id=PROJECT, title="Flow default", title_unconfirmed=requested_kept)


def _result(tmp_path: Path) -> VideoResult:
    saved = tmp_path / "m1.mp4"
    saved.touch()
    return VideoResult(
        status=VideoStatus(media_id="m1", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        local_path=saved,
        project_id=PROJECT,
    )


@pytest.mark.parametrize("unconfirmed", [True, False])
@pytest.mark.parametrize("fmt", ["json", "table"])
def test_t2v_project_name_reports_a_title_flow_did_not_keep(
    tmp_path: Path, unconfirmed: bool, fmt: str
) -> None:
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.cli import main

    client = MagicMock(spec=FlowApiClient)
    client.create_project = AsyncMock(return_value=_kept(unconfirmed))
    client.generate_video = AsyncMock(return_value=_result(tmp_path))
    args = ["video", "t2v", "a sunset", "--model", "veo-fast", "--project-name", "Wanted"]
    args += ["--json"] if fmt == "json" else []
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.data.recorder.OperationRecorder.open", return_value=FakeVideoRecorder()),
        patch("gflow_cli.api.client.FlowApiClient.__aenter__", new_callable=AsyncMock) as enter,
        patch("gflow_cli.api.client.FlowApiClient.__aexit__", new_callable=AsyncMock),
    ):
        enter.return_value = client
        result = CliRunner().invoke(main, args)

    assert result.exit_code == 0, result.output
    if fmt == "json":
        payload = json.loads(result.stdout)
        if unconfirmed:
            assert payload["warnings"] == _kept(True).title_warnings()
        else:
            assert "warnings" not in payload
    else:
        line = describe_result_warning(_kept(True).title_warnings()[0])
        assert (line in " ".join(result.output.split())) is unconfirmed


class _Recorder:
    """The recorder the migrated extend session needs, with every write a no-op."""

    def record_migrated_extend(self, *_a: Any, **_kw: Any) -> None:
        pass

    def record_started_extend(self, *_a: Any, **_kw: Any) -> None:
        pass

    def record_completed_video(self, *_a: Any, **_kw: Any) -> None:
        pass

    repository = SimpleNamespace(note_asset_ui_run=lambda *a, **k: None)


class _ExtendClient:
    def __init__(self, project: ProjectInfo) -> None:
        self.project = project

    async def __aenter__(self) -> _ExtendClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def create_project(self, **_kw: Any) -> ProjectInfo:
        return self.project

    async def extend_video_migrated(self, **kwargs: Any) -> Any:
        from gflow_cli.api.transports.batchexecute import GenerationRecord
        from gflow_cli.api.transports.migrated_extend import ExtendOutcome

        record = GenerationRecord(
            workflow_id="new-wf",
            project_id=PROJECT,
            media_id="new-media",
            status=3,
            video_url=None,
            poster_url=None,
            size_bytes=None,
        )
        outcome = ExtendOutcome(
            record=record, video=None, model_key="k", aspect="16:9", scene_id=SCENE
        )
        return outcome, kwargs["out_path"]


@pytest.mark.asyncio
@pytest.mark.parametrize("unconfirmed", [True, False])
async def test_extend_reports_a_title_flow_did_not_keep(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    unconfirmed: bool,
) -> None:
    from gflow_cli.cli_video import _extend_migrated_session

    monkeypatch.setattr(
        "gflow_cli.cli_video.FlowApiClient", lambda **_kw: _ExtendClient(_kept(unconfirmed))
    )
    await _extend_migrated_session(
        profile_name="p",
        profile_dir=tmp_path,
        media_id=MEDIA,
        prompt="go",
        aspect=None,
        output_file=tmp_path / "out.mp4",
        project_id=None,
        project_name="Wanted",
        as_json=True,
        recorder=_Recorder(),  # type: ignore[arg-type]
    )
    payload = json.loads(capsys.readouterr().out)
    if unconfirmed:
        assert payload["warnings"] == _kept(True).title_warnings()
    else:
        assert "warnings" not in payload


@pytest.mark.asyncio
@pytest.mark.parametrize("unconfirmed", [True, False])
async def test_edit_reports_a_title_flow_did_not_keep(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    unconfirmed: bool,
) -> None:
    from gflow_cli import cli_video_edit
    from gflow_cli.api.video import EditVideoRequest

    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.create_project = AsyncMock(return_value=_kept(unconfirmed))
    client.edit_video = AsyncMock(return_value=_result(tmp_path))
    monkeypatch.setattr(cli_video_edit, "FlowApiClient", lambda **_kw: client)
    monkeypatch.setattr(cli_video_edit, "require_migrated_host", lambda *_a, **_k: None)
    monkeypatch.setattr(cli_video_edit, "validate_edit_inputs", AsyncMock())
    monkeypatch.setattr(
        "gflow_cli.data.recorder.OperationRecorder.open", lambda *_a, **_k: FakeVideoRecorder()
    )
    request = MagicMock(spec=EditVideoRequest)
    request.prompt = "make it night"
    request.source_video = None
    request.source_media_id = MEDIA
    request.model.value = "k"
    request.aspect = None
    request.resolution = None
    request.reference_images = ()

    await cli_video_edit._edit_and_report(  # pyright: ignore[reportPrivateUsage]
        request,
        profile_name="p",
        profile_dir=tmp_path,
        out_dir=None,
        output_file=None,
        as_json=True,
        output_format="json",
        project_id=None,
        project_name="Wanted",
    )
    payload = json.loads(capsys.readouterr().out)
    if unconfirmed:
        assert payload["warnings"] == _kept(True).title_warnings()
    else:
        assert "warnings" not in payload
