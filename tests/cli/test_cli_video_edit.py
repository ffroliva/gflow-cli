"""CLI tests for `gflow video edit`."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus
from gflow_cli.cli import main

_PID = "11111111-1111-1111-1111-111111111111"
_MID = "22222222-2222-2222-2222-222222222222"
_WF = "33333333-3333-3333-3333-333333333333"
_MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def test_video_edit_help_lists_options_including_count() -> None:
    res = CliRunner().invoke(main, ["video", "edit", "--help"])
    assert res.exit_code == 0, res.output
    assert "--ref" in res.output
    assert "--max-credits" in res.output
    assert "--resolution" in res.output
    assert "--count" in res.output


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
        assert "count" not in payload["request"]  # #1948: the count-1 shape is unchanged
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
        return ProjectInfo(project_id=_PID, title=title)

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


@pytest.mark.parametrize("verb", ["r2v", "gen"])
def test_a_video_clip_in_r2v_ref_is_a_usage_error_naming_video_edit(
    tmp_path: Path, client: type[_RecordingClient], verb: str
) -> None:
    """#1540: a clip plus a reference image is `video edit`, so r2v refuses it (exit 2)."""
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    ref = tmp_path / "ref.png"
    ref.write_bytes(_PNG_BYTES)
    res = CliRunner().invoke(
        main, ["video", verb, "glow", "--ref", str(clip), "--ref", str(ref), "--project", _PID]
    )
    assert res.exit_code == 2, res.output
    assert 'gflow video edit <clip> "<prompt>" --ref <image>' in res.output
    assert client.created == []


@pytest.mark.parametrize("bad_count", ["0", "5"])
def test_video_edit_rejects_count_outside_one_to_four(tmp_path: Path, bad_count: str) -> None:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    res = CliRunner().invoke(main, ["video", "edit", str(clip), "glow", "--count", bad_count])
    assert res.exit_code == 2, res.output


def _make_partial_result(
    tmp_path: Path, project_id: str, *, all_failed: bool = False
) -> VideoResult:
    variants: list[VideoResult] = []
    for idx in range(1, 5):
        mid = f"{idx}" * 8 + "-2222-2222-2222-222222222222"
        wf = f"{idx}" * 8 + "-3333-3333-3333-333333333333"
        succeeded = not all_failed and idx in (2, 4)
        local_p: Path | None = None
        if succeeded:
            local_p = tmp_path / f"dl_{idx}.mp4"
            local_p.write_bytes(_MP4_BYTES)
        variants.append(
            VideoResult(
                status=VideoStatus(
                    media_id=mid,
                    status=(
                        "MEDIA_GENERATION_STATUS_SUCCESSFUL"
                        if succeeded
                        else "MEDIA_GENERATION_STATUS_FAILED"
                    ),
                    error_message=None if succeeded else f"variant {idx} failed",
                ),
                local_path=local_p,
                project_id=project_id,
                workflow_id=wf,
                quoted_credits=20,
            )
        )
    primary = next((v for v in variants if v.status.succeeded), variants[0])
    return VideoResult(
        status=primary.status,
        local_path=primary.local_path,
        project_id=primary.project_id,
        workflow_id=primary.workflow_id,
        quoted_credits=20,
        variants=tuple(variants),
    )


def _invoke_multi_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    extra_args: list[str],
    all_failed: bool = False,
) -> tuple[Any, dict[str, Any]]:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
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
            return _make_partial_result(tmp_path, kwargs["project_id"], all_failed=all_failed)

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
                ["video", "edit", str(clip), "glow", "--count", "4", *extra_args],
            )
        return res, captured
    finally:
        reset_settings()


def test_video_edit_count_partial_failure_succeeds_and_numbers_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "dest.mp4"
    res, captured = _invoke_multi_edit(
        tmp_path, monkeypatch, extra_args=["--out-file", str(dest), "--json"]
    )
    assert res.exit_code == 80, res.output
    assert captured["req"].count == 4
    payload = json.loads(res.stdout)
    assert payload["partial"] is True
    assert payload["requested"] == 4
    assert payload["returned"] == 2
    assert len(payload["missing_media_ids"]) == 2
    assert payload["charged"] == "yes"
    assert payload["next_action"] == "reconcile"
    assert payload["retryable"] is False
    assert payload["request"]["count"] == 4
    assert payload["requested_count"] == 4
    assert payload["succeeded_count"] == 2
    assert payload["failed_count"] == 2
    dest_2 = tmp_path / "dest_2.mp4"
    dest_4 = tmp_path / "dest_4.mp4"
    assert dest_2.is_file()
    assert dest_4.is_file()
    assert not (tmp_path / "dest_1.mp4").exists()
    assert not (tmp_path / "dest_3.mp4").exists()
    assert payload["local_paths"] == [str(dest_2), str(dest_4)]
    assert len(payload["media_ids"]) == 2
    assert len(payload["results"]) == 4
    assert [r["index"] for r in payload["results"]] == [1, 2, 3, 4]
    assert [r["succeeded"] for r in payload["results"]] == [False, True, False, True]


def test_video_edit_count_all_failed_exits_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res, _ = _invoke_multi_edit(tmp_path, monkeypatch, extra_args=["--json"], all_failed=True)
    assert res.exit_code == 1, res.output
    payload = json.loads(res.stdout)
    assert payload["status"] == "fail"
    assert payload["succeeded_count"] == 0
    assert payload["failed_count"] == 4


def test_video_edit_count_format_id_emits_succeeded_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res, _ = _invoke_multi_edit(tmp_path, monkeypatch, extra_args=["--output", "id"])
    assert res.exit_code == 80, res.output
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    assert lines == [
        "22222222-2222-2222-2222-222222222222",
        "44444444-2222-2222-2222-222222222222",
    ]


def test_video_edit_count_on_uncatalogued_uuid_refuses_before_project_lookup(
    tmp_path: Path, client: type[_RecordingClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "gflow.db"))
    monkeypatch.delenv("GFLOW_CLI_PROJECT", raising=False)
    reset_settings()
    try:
        res = CliRunner().invoke(
            main,
            ["video", "edit", _MID, "glow", "-n", "2", "--json"],
        )
        assert res.exit_code == 36, res.output
        payload = json.loads(res.stdout)
        assert payload["error"]["charged"] == "no"
        assert client.created == []
    finally:
        reset_settings()


def test_video_edit_count_refuses_directory_at_numbered_destination_pre_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "dest_2.mp4").mkdir()
    res, captured = _invoke_multi_edit(
        tmp_path, monkeypatch, extra_args=["--out-file", str(tmp_path / "dest.mp4"), "--json"]
    )
    assert res.exit_code == 11, res.output
    assert captured == {}
    payload = json.loads(res.stdout)
    assert payload["error"]["charged"] == "no"
    assert "directory" in payload["error"]["detail"]


def test_video_edit_partial_shortfall_and_unknown_non_terminal_variant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    dl1 = tmp_path / "dl_1.mp4"
    dl1.write_bytes(_MP4_BYTES)
    v1 = VideoResult(
        status=VideoStatus(media_id="1" * 8 + "-mid", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        local_path=dl1,
        project_id=_PID,
        workflow_id=_WF,
    )
    v2 = VideoResult(
        status=VideoStatus(media_id="2" * 8 + "-mid", status="MEDIA_GENERATION_STATUS_ACTIVE"),
        local_path=None,
        project_id=_PID,
        workflow_id=_WF,
    )
    partial_res = VideoResult(
        status=v1.status,
        local_path=dl1,
        project_id=_PID,
        workflow_id=_WF,
        variants=(v1, v2),
    )

    class _ShortClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _ShortClient:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **_kwargs: Any) -> VideoResult:
            return partial_res

    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "gflow.db"))
    from gflow_cli.config import reset_settings

    for fmt_args, expected_in in (
        ([], "Saved 1/4 clip(s):"),
        (["--json"], None),
    ):
        reset_settings()
        try:
            with (
                patch("gflow_cli.cli_video_edit._resolve_profile", return_value="default"),
                patch("gflow_cli.cli_video_edit._make_provider_dir", return_value=tmp_path),
                patch("gflow_cli.cli_video_edit.resolve_extend_project", return_value=_PID),
                patch("gflow_cli.cli_video_edit.FlowApiClient", _ShortClient),
            ):
                res = CliRunner().invoke(
                    main,
                    ["video", "edit", str(clip), "glow", "--count", "4", *fmt_args],
                )
            assert res.exit_code == 80, res.output
            if expected_in is not None:
                assert expected_in in res.output
                assert "outcome unknown" in res.output
                assert "2 requested clip(s) were not observed before timeout" in res.output
            else:
                payload = json.loads(res.stdout)
                assert payload["requested"] == 4
                assert payload["returned"] == 1
                assert payload["pending_count"] == 1
                assert payload["results"][1]["outcome"] == "unknown"
        finally:
            reset_settings()


@pytest.mark.parametrize("count", [1, 2])
def test_video_edit_refuses_regular_file_parent_out_file_pre_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    blocker = tmp_path / "not_a_dir"
    blocker.write_bytes(b"file")
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "gflow.db"))
    from gflow_cli.config import reset_settings

    reset_settings()
    try:
        with (
            patch("gflow_cli.cli_video_edit._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video_edit._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video_edit.FlowApiClient") as client_cls,
        ):
            res = CliRunner().invoke(
                main,
                [
                    "video",
                    "edit",
                    str(clip),
                    "glow",
                    "--count",
                    str(count),
                    "--out-file",
                    str(blocker / "out.mp4"),
                    "--json",
                ],
            )
        assert res.exit_code == 11, res.output
        payload = json.loads(res.stdout)
        assert payload["error"]["charged"] == "no"
        assert "not a directory" in payload["error"]["detail"]
        client_cls.assert_not_called()
    finally:
        reset_settings()


def test_video_edit_count_format_id_names_failed_and_pending_clips_when_none_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing saved, one clip still rendering: stderr names it, or it is billed unseen."""
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    failed = VideoResult(
        status=VideoStatus(media_id="mid-failed", status="MEDIA_GENERATION_STATUS_FAILED"),
        local_path=None,
        project_id=_PID,
        workflow_id=_WF,
    )
    pending = VideoResult(
        status=VideoStatus(media_id="mid-pending", status="MEDIA_GENERATION_STATUS_ACTIVE"),
        local_path=None,
        project_id=_PID,
        workflow_id=_WF,
    )

    class _Client:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def edit_video(self, **_kwargs: Any) -> VideoResult:
            return VideoResult(
                status=failed.status,
                local_path=None,
                project_id=_PID,
                workflow_id=_WF,
                variants=(failed, pending),
            )

    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "gflow.db"))
    from gflow_cli.config import reset_settings

    reset_settings()
    try:
        with (
            patch("gflow_cli.cli_video_edit._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video_edit._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video_edit.resolve_extend_project", return_value=_PID),
            patch("gflow_cli.cli_video_edit.FlowApiClient", _Client),
        ):
            res = CliRunner().invoke(
                main, ["video", "edit", str(clip), "glow", "--count", "2", "--output", "id"]
            )
    finally:
        reset_settings()
    assert res.exit_code == 1, res.output
    assert res.stdout == ""
    assert "mid-pending" in res.stderr
    assert "0/2" in res.stderr
