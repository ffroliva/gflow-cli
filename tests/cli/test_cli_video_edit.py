"""CLI tests for `gflow video edit`."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus
from gflow_cli.cli import main

_PID = "11111111-1111-1111-1111-111111111111"
_MID = "22222222-2222-2222-2222-222222222222"
_WF = "33333333-3333-3333-3333-333333333333"
_MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def test_video_edit_help_lists_options_and_no_count() -> None:
    res = CliRunner().invoke(main, ["video", "edit", "--help"])
    assert res.exit_code == 0, res.output
    assert "--ref" in res.output
    assert "--max-credits" in res.output
    assert "--resolution" in res.output
    assert "--count" not in res.output


def test_video_edit_rejects_more_than_five_refs(tmp_path: Path) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(_MP4_BYTES)
    args = ["video", "edit", str(clip), "glow"]
    for i in range(6):
        img = tmp_path / f"r{i}.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n")
        args.extend(["--ref", str(img)])
    res = CliRunner().invoke(main, args)
    assert res.exit_code == 2
    assert "at most 5" in res.output


def test_video_edit_rejects_missing_source_file(tmp_path: Path) -> None:
    res = CliRunner().invoke(main, ["video", "edit", str(tmp_path / "nope.mp4"), "glow"])
    assert res.exit_code == 2
    assert "SOURCE" in res.output


def test_video_edit_uuid_requires_project_when_uncatalogued(tmp_path: Path) -> None:
    with (
        patch("gflow_cli.cli_video_edit._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video_extend.default_project", return_value=None),
        patch("gflow_cli.cli_video_extend.lookup_project_in_catalog", return_value=None),
    ):
        res = CliRunner().invoke(main, ["video", "edit", _MID, "add snow", "--json"])
    assert res.exit_code == 11, res.output
    error = json.loads(res.stdout)["error"]
    assert "--project is required: video edit" in error["detail"]
    assert error["charged"] == "no"


def test_video_edit_json_and_out_file_and_no_max_credits(tmp_path: Path, monkeypatch: Any) -> None:
    clip = tmp_path / "in.mp4"
    downloaded = tmp_path / "dl.mp4"
    dest = tmp_path / "final.mp4"
    ref_img = tmp_path / "ref.png"
    clip.write_bytes(_MP4_BYTES)
    downloaded.write_bytes(_MP4_BYTES)
    ref_img.write_bytes(_PNG_BYTES)

    captured: dict[str, Any] = {}

    class _FakeClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **kwargs: Any) -> VideoResult:
            captured.update(kwargs)
            if kwargs.get("on_started"):
                kwargs["on_started"](
                    VideoStarted(
                        media_id=_MID, project_id=kwargs["project_id"] or _PID, workflow_id=_WF
                    )
                )
            return VideoResult(
                status=VideoStatus(media_id=_MID, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=downloaded,
                project_id=kwargs["project_id"] or _PID,
                workflow_id=_WF,
                quoted_credits=9,
            )

    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "5")
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "gflow.db"))
    from gflow_cli.config import reset_settings

    reset_settings()
    try:
        with (
            patch("gflow_cli.cli_video_edit._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video_edit._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video_edit.resolve_extend_project", return_value=_PID),
            patch("gflow_cli.cli_video_edit.FlowApiClient", _FakeClient),
        ):
            res = CliRunner().invoke(
                main,
                [
                    "video",
                    "edit",
                    str(clip),
                    "golden lantern glow",
                    "--ref",
                    str(ref_img),
                    "--resolution",
                    "720p",
                    "--no-max-credits",
                    "--out-file",
                    str(dest),
                    "--json",
                ],
            )
        assert res.exit_code == 0, res.output
        payload = json.loads(res.output)
        assert payload["status"] == "ok"
        assert payload["command"] == "video edit"
        assert payload["media_id"] == _MID
        assert payload["quoted_credits"] == 9
        assert payload["local_path"] == str(dest)
        assert dest.is_file()
        assert captured["req"].max_credits is None
        assert len(captured["req"].reference_images) == 1
    finally:
        reset_settings()


class _RecordingClient:
    """A FlowApiClient that records project creation and the edit, and spends nothing."""

    created: ClassVar[list[str]] = []
    edits: ClassVar[list[dict[str, Any]]] = []

    def __init__(self, **_kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> _RecordingClient:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None

    async def create_project(self, *, title: str) -> Any:
        self.created.append(title)
        return MagicMock(project_id=_PID)

    async def edit_video(self, **kwargs: Any) -> VideoResult:
        self.edits.append(kwargs)
        return VideoResult(
            status=VideoStatus(media_id=_MID, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=None,
            project_id=kwargs["project_id"],
            workflow_id=_WF,
        )


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[type[_RecordingClient]]:
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "gflow.db"))
    monkeypatch.delenv("GFLOW_CLI_PROJECT", raising=False)
    monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
    reset_settings()
    _RecordingClient.created = []
    _RecordingClient.edits = []
    monkeypatch.setattr("gflow_cli.cli_video_edit._resolve_profile", lambda _p: "default")
    monkeypatch.setattr("gflow_cli.cli_video_edit._make_provider_dir", lambda _p: tmp_path)
    monkeypatch.setattr("gflow_cli.cli_video_edit.FlowApiClient", _RecordingClient)
    yield _RecordingClient
    reset_settings()


def test_unsupported_local_video_is_exit_11_before_any_project(
    tmp_path: Path, client: type[_RecordingClient]
) -> None:
    not_a_video = tmp_path / "notes.mp4"
    not_a_video.write_text("plain text, not a container")
    res = CliRunner().invoke(main, ["video", "edit", str(not_a_video), "glow", "--json"])
    assert res.exit_code == 11, res.output
    error = json.loads(res.stdout)["error"]
    assert error["charged"] == "no"
    assert "cannot upload this file" in error["detail"]
    assert client.created == []
    assert client.edits == []


def test_labs_host_is_exit_36_before_any_project(
    tmp_path: Path, client: type[_RecordingClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.config import reset_settings

    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "labs.google")
    reset_settings()
    res = CliRunner().invoke(main, ["video", "edit", str(clip), "glow", "--json"])
    assert res.exit_code == 36, res.output
    assert client.created == []


def test_the_default_project_pin_is_honoured(
    tmp_path: Path, client: type[_RecordingClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.config import reset_settings

    pinned = "99999999-9999-9999-9999-999999999999"
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_PROJECT", pinned)
    reset_settings()
    res = CliRunner().invoke(main, ["video", "edit", str(clip), "glow", "--json"])
    assert res.exit_code == 0, res.output
    assert client.created == []
    assert client.edits[0]["project_id"] == pinned


def test_a_local_video_without_a_project_gets_one_after_validation(
    tmp_path: Path, client: type[_RecordingClient]
) -> None:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    res = CliRunner().invoke(main, ["video", "edit", str(clip), "golden glow", "--json"])
    assert res.exit_code == 0, res.output
    assert len(client.created) == 1
    assert client.edits[0]["project_id"] == _PID


def test_an_empty_prompt_is_a_usage_error(tmp_path: Path) -> None:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    res = CliRunner().invoke(main, ["video", "edit", str(clip), "   "])
    assert res.exit_code == 2
    assert "PROMPT" in res.output


def test_references_on_an_existing_clip_are_exit_11_before_any_browser(
    tmp_path: Path, client: type[_RecordingClient]
) -> None:
    ref = tmp_path / "ref.png"
    ref.write_bytes(_PNG_BYTES)
    res = CliRunner().invoke(
        main,
        ["video", "edit", _MID, "add snow", "--project", _PID, "--ref", str(ref), "--json"],
    )
    assert res.exit_code == 11, res.output
    error = json.loads(res.stdout)["error"]
    assert error["charged"] == "no"
    assert "not ported" in error["detail"]
    assert client.created == []
    assert client.edits == []


@pytest.fixture
def video_ref_edit(tmp_path: Path) -> Iterator[dict[str, Any]]:
    """`video r2v` with a clip in --ref: capture what reaches the edit driver, spend nothing."""
    seen: dict[str, Any] = {}

    async def fake_edit(request: Any, **kwargs: Any) -> None:
        seen["request"] = request
        seen.update(kwargs)

    with (
        patch("gflow_cli.cli_video_edit._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video_edit.default_project", return_value=_PID),
        patch("gflow_cli.cli_video_edit._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video_edit._edit_and_report", side_effect=fake_edit),
    ):
        yield seen


def _clip_and_image(tmp_path: Path) -> tuple[Path, Path]:
    clip, img = tmp_path / "clip.MOV", tmp_path / "style.png"
    clip.write_bytes(_MP4_BYTES)
    img.write_bytes(_PNG_BYTES)
    return clip, img


@pytest.mark.parametrize("verb", ["r2v", "generate"])
def test_a_video_ref_routes_r2v_onto_the_edit_wire(
    tmp_path: Path, video_ref_edit: dict[str, Any], verb: str
) -> None:
    """A clip among the --ref files is Flow's jIps6 edit: clip as source, images as refs."""
    from gflow_cli.api.video import EDIT_DEFAULT_MODEL

    clip, img = _clip_and_image(tmp_path)
    args = ["video", verb, "restyle", "--ref", str(img), "--ref", str(clip)]
    res = CliRunner().invoke(main, args)
    assert res.exit_code == 0, res.output
    request = video_ref_edit["request"]
    assert request.source_video == clip.resolve()
    assert request.reference_images == (img.resolve(),)
    assert request.model is EDIT_DEFAULT_MODEL
    assert request.aspect.value == "portrait"  # r2v's own 9:16 default, as the MCP twin sends
    assert video_ref_edit["cli_command"] == "video r2v"
    assert video_ref_edit["project_id"] == _PID


def test_a_video_ref_keeps_an_explicit_aspect_and_model(
    tmp_path: Path, video_ref_edit: dict[str, Any]
) -> None:
    from gflow_cli.api.video import Aspect, VideoModel

    clip, _img = _clip_and_image(tmp_path)
    args = ["video", "r2v", "x", "--ref", str(clip), "--aspect", "16:9", "--model", "omni-flash"]
    res = CliRunner().invoke(main, args)
    assert res.exit_code == 0, res.output
    assert video_ref_edit["request"].aspect is Aspect.LANDSCAPE
    assert video_ref_edit["request"].model is VideoModel.OMNI_FLASH


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--model", "veo-lite"], "needs an Omni edit model"),
        (["--count", "2"], "renders one clip"),
        (["--duration", "6"], "clip's own length"),
        (["--reference-entity", _MID], "saved character"),
        (["--prompt", "@Captain walks"], "@Name mentions"),
        (["--prompt", "  "], "PROMPT must not be empty"),
    ],
)
def test_a_video_ref_refuses_what_the_edit_wire_cannot_carry(
    tmp_path: Path, video_ref_edit: dict[str, Any], extra: list[str], message: str
) -> None:
    clip, _img = _clip_and_image(tmp_path)
    prompt = extra[1] if extra[:1] == ["--prompt"] else "x"
    extra = extra[2:] if extra[:1] == ["--prompt"] else extra
    res = CliRunner().invoke(main, ["video", "r2v", prompt, "--ref", str(clip), *extra])
    assert res.exit_code == 2, res.output
    assert message in res.output
    assert "request" not in video_ref_edit


def test_a_video_ref_refuses_two_clips_and_six_images(
    tmp_path: Path, video_ref_edit: dict[str, Any]
) -> None:
    clip, img = _clip_and_image(tmp_path)
    two = CliRunner().invoke(main, ["video", "r2v", "x", "--ref", str(clip), "--ref", str(clip)])
    assert two.exit_code == 2
    assert "at most one video --ref" in two.output
    args = ["video", "r2v", "x", "--ref", str(clip)] + ["--ref", str(img)] * 6
    six = CliRunner().invoke(main, args)
    assert six.exit_code == 2
    assert "at most 5 image --ref" in six.output
    assert "request" not in video_ref_edit
