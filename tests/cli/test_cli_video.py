"""Click-runner tests for the `gflow video t2v` command (Phase B restoration)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.video import VideoModel
from gflow_cli.cli_video import video
from gflow_cli.data.models import AssetKind
from tests.cli.fakes import FakeVideoRecorder


def _make_result(succeeded: bool, local_path: Path | None = None) -> object:
    """Build a fake VideoResult."""
    from gflow_cli.api.video import VideoResult, VideoStatus

    status = VideoStatus(
        media_id="test-uuid",
        status=(
            "MEDIA_GENERATION_STATUS_SUCCESSFUL" if succeeded else "MEDIA_GENERATION_STATUS_FAILED"
        ),
    )
    return VideoResult(status=status, local_path=local_path)


def test_t2v_requires_prompt() -> None:
    runner = CliRunner()
    result = runner.invoke(video, ["t2v"])
    assert result.exit_code != 0


def test_t2v_invokes_transport_and_prints_path(tmp_path: Path) -> None:
    runner = CliRunner()
    expected_path = tmp_path / "test-uuid.mp4"
    expected_path.touch()
    _ = _make_result(succeeded=True, local_path=expected_path)

    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._run_t2v", new_callable=AsyncMock) as mock_run,
    ):
        mock_run.return_value = None
        result = runner.invoke(video, ["t2v", "a golden sunset"])

    assert result.exit_code == 0
    mock_run.assert_awaited_once()


def test_t2v_accepts_aspect_option(tmp_path: Path) -> None:
    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._run_t2v", new_callable=AsyncMock),
    ):
        result = runner.invoke(video, ["t2v", "prompt", "--aspect", "16:9"])
    assert result.exit_code == 0


def test_t2v_rejects_invalid_aspect(tmp_path: Path) -> None:
    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
    ):
        result = runner.invoke(video, ["t2v", "prompt", "--aspect", "4:3"])
    assert result.exit_code != 0


def test_t2v_does_not_instantiate_ui_automation_transport_directly(tmp_path: Path) -> None:
    """After Task 7, _run_t2v must go through FlowApiClient, not UiAutomationTransport directly.

    We verify this by monkeypatching UiAutomationTransport.__init__ to blow up,
    and patching FlowApiClient.generate_video to return a stub result. If the CLI
    path still instantiates UiAutomationTransport directly, the test will fail.
    """
    from gflow_cli.api.video import VideoResult, VideoStatus

    stub_result = VideoResult(
        status=VideoStatus(media_id="test-uuid", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        local_path=tmp_path / "test-uuid.mp4",
    )
    (tmp_path / "test-uuid.mp4").touch()

    runner = CliRunner()

    def _sentinel_init(self: object, *args: object, **kwargs: object) -> None:
        raise AssertionError(
            "UiAutomationTransport.__init__ was called directly — "
            "_run_t2v must route through FlowApiClient"
        )

    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch(
            "gflow_cli.api.transports.ui_automation.UiAutomationTransport.__init__",
            _sentinel_init,
        ),
        patch(
            "gflow_cli.api.client.FlowApiClient.generate_video",
            new_callable=AsyncMock,
            return_value=stub_result,
        ),
        patch(
            "gflow_cli.api.client.FlowApiClient.__aenter__",
            new_callable=AsyncMock,
            return_value=None,
        ) as mock_enter,
        patch(
            "gflow_cli.api.client.FlowApiClient.__aexit__",
            new_callable=AsyncMock,
        ),
    ):
        # Patch __aenter__ to return the client itself
        from gflow_cli.api.client import FlowApiClient

        mock_enter.return_value = FlowApiClient.__new__(FlowApiClient)
        mock_enter.return_value.generate_video = AsyncMock(return_value=stub_result)
        result = runner.invoke(video, ["t2v", "a golden sunset"])

    # The sentinel must NOT have fired — exit_code 0 proves it (or at least no
    # AssertionError from the sentinel).
    assert "UiAutomationTransport.__init__ was called directly" not in (result.output or "")
    # Exit code may be non-zero for other reasons (profile resolution, etc.) but
    # the sentinel assertion must not appear.
    assert result.exception is None or not isinstance(result.exception, AssertionError)


def test_t2v_records_started_then_completed(tmp_path: Path) -> None:
    """Recorder.record_started_video is called via on_started callback, then
    record_completed_video is called after generate_video returns."""
    from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus

    saved = tmp_path / "test-uuid.mp4"
    saved.touch()

    stub_result = VideoResult(
        status=VideoStatus(
            media_id="m1",
            status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
        ),
        local_path=saved,
        project_id="p1",
        flow_operation_id="o1",
    )

    fake_recorder = FakeVideoRecorder()

    async def fake_generate_video(
        *, req, out_dir, project_id=None, poll_timeout_s=None, download, on_started
    ):
        if on_started is not None:
            import inspect

            result_or_coro = on_started(
                VideoStarted(media_id="m1", project_id="p1", flow_operation_id="o1")
            )
            if inspect.isawaitable(result_or_coro):
                await result_or_coro
        return stub_result

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.data.recorder.OperationRecorder.open", return_value=fake_recorder),
        patch(
            "gflow_cli.api.client.FlowApiClient.__aenter__",
            new_callable=AsyncMock,
        ) as mock_enter,
        patch(
            "gflow_cli.api.client.FlowApiClient.__aexit__",
            new_callable=AsyncMock,
        ),
    ):
        from gflow_cli.api.client import FlowApiClient

        fake_client = MagicMock(spec=FlowApiClient)

        fake_client.create_project = AsyncMock(return_value=ProjectInfo(project_id="p1", title="t"))
        fake_client.generate_video = fake_generate_video
        mock_enter.return_value = fake_client

        result = runner.invoke(video, ["t2v", "x"])

    assert result.exit_code == 0, result.output
    assert len(fake_recorder.started) == 1
    started_kwargs = fake_recorder.started[0]
    assert started_kwargs["profile_name"] == "default"
    assert started_kwargs["started"].media_id == "m1"
    assert len(fake_recorder.completed) == 1
    completed_kwargs = fake_recorder.completed[0]
    assert completed_kwargs["result"] is stub_result
    assert fake_recorder.closed is True


# ---------------------------------------------------------------------------
# --json output (mirrors the image json output tests).
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("no_retired_models")
def test_a_retirement_warning_reaches_stderr_and_leaves_json_stdout_clean(
    tmp_path: Path,
) -> None:
    """#1375: the warning the video chokepoint logs during a run goes to stderr through the
    CLI's own logging set-up (``gflow`` main), and ``--json`` stdout stays one JSON document."""
    import json as _json
    from datetime import date

    from gflow_cli.api.model_catalog import warn_if_retiring
    from gflow_cli.api.video import VideoModel, VideoResult, VideoStatus
    from gflow_cli.cli import main

    saved = tmp_path / "m1.mp4"
    saved.touch()

    async def fake_generate_video(*, req, **_):
        warn_if_retiring(VideoModel.VEO_3_1_FAST, today=date(2026, 12, 4))  # as the chokepoint does
        return VideoResult(
            status=VideoStatus(media_id="m1", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=saved,
            project_id="p1",
        )

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.data.recorder.OperationRecorder.open", return_value=FakeVideoRecorder()),
        patch("gflow_cli.api.client.FlowApiClient.__aenter__", new_callable=AsyncMock) as enter,
        patch("gflow_cli.api.client.FlowApiClient.__aexit__", new_callable=AsyncMock),
    ):
        from gflow_cli.api.client import FlowApiClient

        fake_client = MagicMock(spec=FlowApiClient)

        fake_client.create_project = AsyncMock(return_value=ProjectInfo(project_id="p1", title="t"))
        fake_client.generate_video = fake_generate_video
        enter.return_value = fake_client
        result = runner.invoke(main, ["video", "t2v", "a sunset", "--model", "veo-fast", "--json"])

    assert result.exit_code == 0, result.output
    assert _json.loads(result.stdout)["media_id"] == "m1"  # one clean JSON document
    assert "model.retiring" in result.stderr
    assert "model.retiring" not in result.stdout


def test_t2v_json_emits_clean_machine_readable_result(tmp_path: Path) -> None:
    """`gflow video t2v --json` emits a pure-JSON document on stdout (no
    progress chatter) when the generation succeeds."""
    import json as _json

    from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus

    saved = tmp_path / "test-uuid.mp4"
    saved.touch()
    stub_result = VideoResult(
        status=VideoStatus(media_id="m1", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        local_path=saved,
        project_id="p1",
        flow_operation_id="o1",
    )

    fake_recorder = FakeVideoRecorder()

    async def fake_generate_video(
        *, req, out_dir, project_id=None, poll_timeout_s=None, download, on_started
    ):
        if on_started is not None:
            import inspect

            res = on_started(VideoStarted(media_id="m1", project_id="p1", flow_operation_id="o1"))
            if inspect.isawaitable(res):
                await res
        return stub_result

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.data.recorder.OperationRecorder.open", return_value=fake_recorder),
        patch(
            "gflow_cli.api.client.FlowApiClient.__aenter__",
            new_callable=AsyncMock,
        ) as mock_enter,
        patch("gflow_cli.api.client.FlowApiClient.__aexit__", new_callable=AsyncMock),
    ):
        from gflow_cli.api.client import FlowApiClient

        fake_client = MagicMock(spec=FlowApiClient)

        fake_client.create_project = AsyncMock(return_value=ProjectInfo(project_id="p1", title="t"))
        fake_client.generate_video = fake_generate_video
        mock_enter.return_value = fake_client

        result = runner.invoke(video, ["t2v", "a sunset", "--json"])

    assert result.exit_code == 0, result.output
    # Pure JSON: anything that doesn't parse cleanly means progress chatter leaked.
    data = _json.loads(result.output)
    assert data["status"] == "ok"
    assert data["command"] == "video t2v"
    assert data["succeeded"] is True
    assert data["media_id"] == "m1"
    assert data["request"]["mode"] == "t2v"


def test_t2v_json_failed_gen_emits_exactly_one_payload(tmp_path: Path) -> None:
    """A failed `video t2v --json` must emit EXACTLY ONE JSON document on
    stdout and exit 1 — not two.

    Regression guard for the bug where `_generate_and_report` emitted the
    failed `video_result` payload + raised `SystemExit(1)`, and
    `run_with_handlers(as_json=True)`'s `except BaseException` clause caught
    the SystemExit and appended a SECOND `UnexpectedError` JSON document
    behind the first — making `json.loads(stdout)` raise `Extra data` and
    defeating the whole point of `--json` for a programmatic caller.
    """
    import json as _json

    from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus

    failed_result = VideoResult(
        status=VideoStatus(
            media_id="m_fail",
            status="MEDIA_GENERATION_STATUS_FAILED",
            failure_reasons=("safety_filter",),
        ),
        local_path=None,
        project_id="p_fail",
        flow_operation_id="o_fail",
    )

    fake_recorder = FakeVideoRecorder()

    async def fake_generate_video(
        *, req, out_dir, project_id=None, poll_timeout_s=None, download, on_started
    ):
        if on_started is not None:
            import inspect

            res = on_started(
                VideoStarted(media_id="m_fail", project_id="p_fail", flow_operation_id="o_fail")
            )
            if inspect.isawaitable(res):
                await res
        return failed_result

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.data.recorder.OperationRecorder.open", return_value=fake_recorder),
        patch(
            "gflow_cli.api.client.FlowApiClient.__aenter__",
            new_callable=AsyncMock,
        ) as mock_enter,
        patch("gflow_cli.api.client.FlowApiClient.__aexit__", new_callable=AsyncMock),
    ):
        from gflow_cli.api.client import FlowApiClient

        fake_client = MagicMock(spec=FlowApiClient)

        fake_client.create_project = AsyncMock(return_value=ProjectInfo(project_id="p1", title="t"))
        fake_client.generate_video = fake_generate_video
        mock_enter.return_value = fake_client

        result = runner.invoke(video, ["t2v", "a sunset", "--json"])

    # Exit code matches the failed-gen contract.
    assert result.exit_code == 1, result.output
    # `json.loads` succeeds iff stdout is exactly ONE JSON document.
    # If a SECOND `UnexpectedError` payload leaks in (the old bug),
    # `json.loads` raises ``json.JSONDecodeError: Extra data``.
    data = _json.loads(result.output)
    assert data["status"] == "fail"
    assert data["command"] == "video t2v"
    assert data["succeeded"] is False
    assert data["media_id"] == "m_fail"
    assert data["generation_status"] == "MEDIA_GENERATION_STATUS_FAILED"
    assert data["failure_reasons"] == ["safety_filter"]
    # Belt-and-braces: assert no second top-level JSON object follows.
    # `{...}{...}` would parse only the first object with `raw_decode`, then
    # leave non-whitespace trailing chars — the assertion below catches that.
    decoder = _json.JSONDecoder()
    _, end = decoder.raw_decode(result.output)
    trailing = result.output[end:].strip()
    assert trailing == "", (
        f"stdout had a second JSON document after the failed-gen payload: {trailing[:200]!r}"
    )


def test_t2v_records_cloud_storage_info_for_downloaded_video(tmp_path: Path) -> None:
    from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus
    from gflow_cli.storage import CloudStorageInfo

    saved = tmp_path / "test-uuid.mp4"
    cloud_info = CloudStorageInfo(
        uri="s3://bucket/prefix/videos/2026-05-28/test-uuid.mp4",
        provider="s3",
    )
    stub_result = VideoResult(
        status=VideoStatus(
            media_id="m1",
            status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
        ),
        local_path=saved,
        project_id="p1",
        flow_operation_id="o1",
    )

    fake_recorder = FakeVideoRecorder()

    async def fake_generate_video(
        *, req, out_dir, project_id=None, poll_timeout_s=None, download, on_started
    ):
        if on_started is not None:
            import inspect

            result_or_coro = on_started(
                VideoStarted(media_id="m1", project_id="p1", flow_operation_id="o1")
            )
            if inspect.isawaitable(result_or_coro):
                await result_or_coro
        return stub_result

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.data.recorder.OperationRecorder.open", return_value=fake_recorder),
        patch(
            "gflow_cli.cli_video.cloud_info_from_path",
            return_value=cloud_info,
        ) as cloud_info_mock,
        patch(
            "gflow_cli.api.client.FlowApiClient.__aenter__",
            new_callable=AsyncMock,
        ) as mock_enter,
        patch("gflow_cli.api.client.FlowApiClient.__aexit__", new_callable=AsyncMock),
    ):
        from gflow_cli.api.client import FlowApiClient

        fake_client = MagicMock(spec=FlowApiClient)

        fake_client.create_project = AsyncMock(return_value=ProjectInfo(project_id="p1", title="t"))
        fake_client.generate_video = fake_generate_video
        mock_enter.return_value = fake_client

        result = runner.invoke(video, ["t2v", "x"])

    assert result.exit_code == 0, result.output
    completed_kwargs = fake_recorder.completed[0]
    assert completed_kwargs["cloud_storage_info"] == cloud_info
    cloud_info_mock.assert_called_once_with(saved)


# ---------------------------------------------------------------------------
# r2v reference-cap CLI guard (mirrors the i2i ref-cap tests).
# ---------------------------------------------------------------------------


def test_r2v_rejects_over_cap_for_veo_fast(tmp_path: Path) -> None:
    """4 --ref against veo-fast (cap 3) -> exit 2 + UsageError message."""
    runner = CliRunner()
    refs: list[Path] = []
    for i in range(4):
        p = tmp_path / f"r{i}.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\n")
        refs.append(p)
    args = ["r2v", "a prompt", "--model", "veo-fast"]
    for r in refs:
        args.extend(["--ref", str(r)])
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
    ):
        result = runner.invoke(video, args)
    assert result.exit_code == 2, result.output
    assert "at most 3 reference" in result.output
    assert "got 4" in result.output


def test_r2v_rejects_quality_model(tmp_path: Path) -> None:
    """veo-quality does not support R2V (cap 0) -> exit 2 even with 1 --ref."""
    runner = CliRunner()
    ref = tmp_path / "r.png"
    ref.write_bytes(b"\x89PNG\r\n\x1a\n")
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
    ):
        result = runner.invoke(
            video, ["r2v", "a prompt", "--model", "veo-quality", "--ref", str(ref)]
        )
    assert result.exit_code == 2, result.output
    assert "does not support R2V" in result.output


@pytest.mark.parametrize(
    ("images", "characters"), [(0, 4), (2, 2)], ids=["characters-only", "mixed"]
)
def test_r2v_cap_counts_images_and_characters(images: int, characters: int, tmp_path: Path) -> None:
    """veo-lite takes 3 references, images and characters together: exit 2, not exit 1."""
    args = ["r2v", "a prompt", "--model", "veo-lite"]
    for i in range(images):
        p = tmp_path / f"r{i}.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\n")
        args += ["--ref", str(p)]
    for i in range(characters):
        args += ["--reference-entity", f"e{i}", "--reference-entity-name", f"N{i}"]
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._run_r2v", new_callable=AsyncMock) as mock_run,
    ):
        result = CliRunner().invoke(video, args)
    assert result.exit_code == 2, result.output
    assert "at most 3 references (images + characters); got 4" in result.output
    mock_run.assert_not_awaited()


@pytest.mark.parametrize(
    "extra",
    [[], ["--reference-entity-name", "Bob"]],
    ids=["nothing", "name-without-id"],
)
def test_r2v_without_ref_or_entity_is_a_usage_error(extra: list[str], tmp_path: Path) -> None:
    """#1213: r2v needs --ref or --reference-entity (the MCP twin's rule); exit 2, no run."""
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._run_r2v", new_callable=AsyncMock) as mock_run,
    ):
        result = CliRunner().invoke(video, ["r2v", "a prompt", *extra])
    assert result.exit_code == 2, result.output
    assert "--ref" in result.output
    assert "--reference-entity" in result.output
    mock_run.assert_not_awaited()


@pytest.mark.parametrize(
    ("ids", "names"), [(["e1"], ["Bob"]), (["e1", "e2"], ["Bob", "Ana"])], ids=["one", "several"]
)
def test_r2v_runs_with_only_a_character(ids: list[str], names: list[str], tmp_path: Path) -> None:
    """#1213: a saved character alone is a reference; r2v runs with no --ref."""
    args = ["r2v", "a knight", "--model", "veo-fast"]
    for eid, name in zip(ids, names, strict=True):
        args += ["--reference-entity", eid, "--reference-entity-name", name]
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._run_r2v", new_callable=AsyncMock) as mock_run,
    ):
        result = CliRunner().invoke(video, args)
    assert result.exit_code == 0, result.output
    kwargs = mock_run.await_args.kwargs
    assert kwargs["refs"] == ()
    assert kwargs["reference_entities"] == tuple(ids)
    assert kwargs["reference_entity_names"] == tuple(names)


def test_r2v_accepts_seven_refs_for_omni_flash(tmp_path: Path) -> None:
    """omni-flash accepts up to 7 refs; the cap guard must pass them through."""
    runner = CliRunner()
    refs: list[Path] = []
    for i in range(7):
        p = tmp_path / f"r{i}.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\n")
        refs.append(p)
    args = ["r2v", "a prompt", "--model", "omni-flash"]
    for r in refs:
        args.extend(["--ref", str(r)])
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._run_r2v", new_callable=AsyncMock) as mock_run,
    ):
        mock_run.return_value = None
        result = runner.invoke(video, args)
    assert result.exit_code == 0, result.output
    mock_run.assert_awaited_once()


# ---------------------------------------------------------------------------
# i2v model/mode compatibility (issue #125).
# ---------------------------------------------------------------------------


def test_i2v_model_choice_includes_omni() -> None:
    """omni-1.2-flash is a selectable --model for i2v (start-only; the 2026-08-03
    wire re-capture resolved the #125 exclusion), and 10 is a valid duration."""
    import click

    i2v_cmd = video.commands["i2v"]
    model_param = next(p for p in i2v_cmd.params if p.name == "model")
    assert isinstance(model_param.type, click.Choice)
    assert "omni-1.2-flash" in list(model_param.type.choices)
    duration_param = next(p for p in i2v_cmd.params if p.name == "duration")
    assert isinstance(duration_param.type, click.Choice)
    assert "10" in list(duration_param.type.choices)
    assert "veo-lite" in list(model_param.type.choices)

    # t2v likewise keeps omni-1.2-flash as a valid choice.
    t2v_cmd = video.commands["t2v"]
    t2v_model = next(p for p in t2v_cmd.params if p.name == "model")
    assert isinstance(t2v_model.type, click.Choice)
    assert "omni-1.2-flash" in list(t2v_model.type.choices)


def test_i2v_accepts_omni_end_frame_via_cli(tmp_path: Path) -> None:
    """`--model omni-1.2-flash --end-frame` runs through the real Click surface (#626).

    The unit-level test above drives `_run_i2v` directly; this one goes through
    argument parsing so a Click `Choice` or option-level guard reintroducing the
    rejection is caught too.
    """
    from gflow_cli.api.video import VideoModel

    start = tmp_path / "start.png"
    end = tmp_path / "end.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")
    end.write_bytes(b"\x89PNG\r\n\x1a\n")
    runner = CliRunner()
    captured: dict[str, object] = {}

    async def _capture(request: object, **_k: object) -> None:
        captured["request"] = request

    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = runner.invoke(
            video,
            [
                "i2v",
                str(start),
                "rise up",
                "--model",
                "omni-1.2-flash",
                "--end-frame",
                str(end),
            ],
        )
    assert result.exit_code == 0, result.output
    request = captured["request"]
    assert request.model is VideoModel.OMNI_1_2_FLASH  # type: ignore[attr-defined]
    assert request.end_image == end  # type: ignore[attr-defined]


def test_i2v_run_defaults_to_veo_lite_when_model_omitted(tmp_path: Path) -> None:
    """_run_i2v with model=None resolves the request model to veo-lite (#125)."""
    import asyncio

    from gflow_cli.api.video import VideoModel
    from gflow_cli.cli_video import _I2VParams, _run_i2v

    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    start = tmp_path / "start.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")

    with patch("gflow_cli.cli_video._generate_and_report", new=_capture):
        asyncio.run(
            _run_i2v(
                profile_name="default",
                profile_dir=tmp_path,
                params=_I2VParams(image=str(start), prompt="rise up", aspect="9:16", model=None),
                out_dir=None,
            )
        )

    request = captured["request"]
    assert request.model is VideoModel.VEO_3_1_LITE  # type: ignore[attr-defined]


def test_i2v_run_accepts_omni_flash_start_only(tmp_path: Path) -> None:
    """Start-only i2v with omni-flash is accepted (2026-08-03 wire re-capture,
    refs #125) and the request carries OMNI_FLASH through to generation."""
    import asyncio

    from gflow_cli.api.video import VideoModel
    from gflow_cli.cli_video import _I2VParams, _run_i2v

    start = tmp_path / "start.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")
    captured: dict[str, object] = {}

    async def _capture(request: object, **_k: object) -> None:
        captured["request"] = request

    with patch("gflow_cli.cli_video._generate_and_report", new=_capture):
        asyncio.run(
            _run_i2v(
                profile_name="default",
                profile_dir=tmp_path,
                params=_I2VParams(
                    image=str(start), prompt="rise up", aspect="9:16", model="omni-flash"
                ),
                out_dir=None,
            )
        )

    request = captured["request"]
    assert request.model is VideoModel.OMNI_FLASH  # type: ignore[attr-defined]


def test_i2v_run_accepts_omni_flash_with_end_frame(tmp_path: Path) -> None:
    """omni-flash + --end-frame reaches generation with BOTH frames bound (#626).

    Flow shipped first+last for Omni 1.1 Flash, and a route-aborted capture on
    2026-09-02 proved the wire route: the submit fired
    ``video:batchAsyncGenerateVideoStartAndEndImage`` with a non-null
    ``startImage`` AND ``endImage``. The pre-spend rejection this replaces
    (exit 17) is gone for i2v; asserting both images survive onto the request
    is what would fail if the guard were reinstated.
    """
    import asyncio

    from gflow_cli.api.video import VideoModel
    from gflow_cli.cli_video import _I2VParams, _run_i2v

    start = tmp_path / "start.png"
    end = tmp_path / "end.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")
    end.write_bytes(b"\x89PNG\r\n\x1a\n")
    captured: dict[str, object] = {}

    async def _capture(request: object, **_k: object) -> None:
        captured["request"] = request

    with patch("gflow_cli.cli_video._generate_and_report", new=_capture):
        asyncio.run(
            _run_i2v(
                profile_name="default",
                profile_dir=tmp_path,
                params=_I2VParams(
                    image=str(start),
                    prompt="rise up",
                    aspect="9:16",
                    model="omni-flash",
                    end_frame=str(end),
                ),
                out_dir=None,
            )
        )

    request = captured["request"]
    assert request.model is VideoModel.OMNI_FLASH  # type: ignore[attr-defined]
    assert request.start_image == start  # type: ignore[attr-defined]
    assert request.end_image == end  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# i2v flag rename: --initial-frame / --end-frame (issue #122).
# ---------------------------------------------------------------------------


def test_i2v_positional_image_back_compat(tmp_path: Path) -> None:
    """Two-positional back-compat form (IMAGE PROMPT) routes start_image correctly."""
    import asyncio

    from gflow_cli.api.video import VideoModel
    from gflow_cli.cli_video import _I2VParams, _run_i2v

    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    start = tmp_path / "start.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")

    # CliRunner-level: two positionals, no --initial-frame
    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = runner.invoke(video, ["i2v", str(start), "rise up"])
    assert result.exit_code == 0, result.output

    # Also verify _run_i2v internal path for completeness
    with patch("gflow_cli.cli_video._generate_and_report", new=_capture):
        asyncio.run(
            _run_i2v(
                profile_name="default",
                profile_dir=tmp_path,
                params=_I2VParams(image=str(start), prompt="rise up", aspect="9:16"),
                out_dir=None,
            )
        )
    request = captured["request"]
    assert request.model is VideoModel.VEO_3_1_LITE  # type: ignore[attr-defined]
    assert request.start_image == start  # type: ignore[attr-defined]


def test_i2v_initial_frame_flag(tmp_path: Path) -> None:
    """--initial-frame resolves as the start image (swap logic verification)."""
    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    start = tmp_path / "hero.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = runner.invoke(
            video,
            ["i2v", "--initial-frame", str(start), "slow push-in"],
        )
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert captured["request"].start_image == start  # type: ignore[attr-defined]
    assert captured["request"].prompt == "slow push-in"  # type: ignore[attr-defined]


def test_i2v_initial_frame_takes_precedence_over_positional(tmp_path: Path) -> None:
    """When both --initial-frame and positional IMAGE are given, --initial-frame wins."""
    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    flag_img = tmp_path / "flag.png"
    flag_img.write_bytes(b"\x89PNG\r\n\x1a\n")
    positional_img = tmp_path / "positional.png"
    positional_img.write_bytes(b"\x89PNG\r\n\x1a\n")

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = runner.invoke(
            video,
            ["i2v", str(positional_img), "--initial-frame", str(flag_img), "motion prompt"],
        )
    assert result.exit_code == 0, result.output
    assert "initial-frame" in result.stderr
    assert str(flag_img) in result.stderr
    assert str(positional_img) in result.stderr
    assert captured["request"].start_image == flag_img  # type: ignore[attr-defined]
    assert captured["request"].prompt == "motion prompt"  # type: ignore[attr-defined]


def _i2v_with_one_positional(tmp_path: Path, positional: str) -> tuple[Any, list[object]]:
    (tmp_path / "frame.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    sent: list[object] = []

    async def _capture(request: object, **_kwargs: object) -> None:
        sent.append(request)

    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = CliRunner().invoke(video, ["i2v", "--initial-frame", "frame.png", positional])
    return result, sent


@pytest.mark.parametrize("image", ["hero.png", "anim.gif", "550e8400-e29b-41d4-a716-446655440000"])
def test_i2v_refuses_an_image_where_the_prompt_should_be(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, image: str
) -> None:
    """A forgotten PROMPT used to bill a clip whose prompt was the file name."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "anim.gif").write_bytes(b"GIF89a")
    result, sent = _i2v_with_one_positional(tmp_path, image)
    assert result.exit_code == 2, result.output
    assert f"PROMPT is missing: {image}" in result.stderr
    assert sent == []


def test_i2v_refuses_a_second_image_where_the_prompt_should_be(tmp_path: Path) -> None:
    """``i2v hero.png frame.png`` names two images and no PROMPT."""
    for name in ("hero.png", "frame.png"):
        (tmp_path / name).write_bytes(b"\x89PNG\r\n\x1a\n")
    with patch("gflow_cli.cli_video._generate_and_report", side_effect=AssertionError("billed")):
        result = CliRunner().invoke(
            video, ["i2v", str(tmp_path / "hero.png"), str(tmp_path / "frame.png")]
        )
    assert result.exit_code == 2, result.output
    assert "PROMPT is missing" in result.stderr


@pytest.mark.parametrize(
    "prompt",
    [
        "slow pan",
        "day/night. take v2",
        "missing.png",
        "folder.png",
        "notes.txt",
        "pan " * 2000 + ".png",
    ],
    ids=["words", "slash-and-dot", "no-such-file", "folder", "text-file", "very-long"],
)
def test_i2v_keeps_a_prompt_that_is_not_an_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prompt: str
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "folder.png").mkdir()
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    result, sent = _i2v_with_one_positional(tmp_path, prompt)
    assert result.exit_code == 0, result.output
    assert sent[0].prompt == prompt  # type: ignore[attr-defined]


@pytest.mark.parametrize("flag", [None, "absolute", "./frame.png"])
def test_i2v_no_ignored_image_warning_without_distinct_conflicting_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str | None
) -> None:
    monkeypatch.chdir(tmp_path)
    image = tmp_path / "frame.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")

    async def _capture(request: object, **_kwargs: object) -> None:
        return None

    args = ["i2v", str(image), "motion prompt"]
    if flag:
        args[2:2] = ["--initial-frame", str(image) if flag == "absolute" else flag]
    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = runner.invoke(video, args)
    assert result.exit_code == 0, result.output
    assert result.stderr == ""


@pytest.mark.parametrize("ignored", ["550e8400-e29b-41d4-a716-446655440000", "loop.png"])
def test_i2v_warns_for_an_ignored_positional_that_is_not_the_selected_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ignored: str
) -> None:
    """A media id is not the local file of that name, and a symlink loop must not stop the run."""
    monkeypatch.chdir(tmp_path)
    if ignored == "loop.png":
        try:
            Path(ignored).symlink_to(ignored)
        except OSError:
            pytest.skip("creating a symlink needs a privilege here")
        selected = tmp_path / "frame.png"
    else:
        selected = tmp_path / ignored
    selected.write_bytes(b"\x89PNG\r\n\x1a\n")

    async def _capture(_request: object, **_kwargs: object) -> None:
        return None

    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = CliRunner().invoke(
            video, ["i2v", ignored, "motion prompt", "--initial-frame", str(selected)]
        )
    assert result.exit_code == 0, result.output
    assert f"Warning: ignoring {ignored};" in result.stderr


@pytest.mark.parametrize("case", ["media-id-case", "hard-link", "unreadable-positional"])
def test_i2v_override_warning_tolerates_case_and_unreadable_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """One media id in two cases is one image; an unreadable ignored argument stops nothing."""
    selected = tmp_path / "frame.png"
    selected.write_bytes(b"\x89PNG\r\n\x1a\n")
    if case == "media-id-case":
        positional = "550e8400-e29b-41d4-a716-446655440000"
        flag = positional.upper()
    elif case == "hard-link":
        os.link(selected, tmp_path / "alias.png")
        positional, flag = str(tmp_path / "alias.png"), str(selected)
    else:
        positional, flag = "unreadable.png", str(selected)

        def _samefile(_first: str, _second: str) -> bool:
            raise OSError(6, "invalid handle")

        monkeypatch.setattr(os.path, "samefile", _samefile)

    async def _capture(_request: object, **_kwargs: object) -> None:
        return None

    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = CliRunner().invoke(
            video, ["i2v", positional, "motion prompt", "--initial-frame", flag]
        )
    assert result.exit_code == 0, result.output
    assert ("Warning: ignoring" in result.stderr) is (case == "unreadable-positional")


def test_i2v_initial_frame_warning_keeps_json_stdout_clean(tmp_path: Path) -> None:
    import json

    import click

    flag_img = tmp_path / "start.png"
    positional_img = tmp_path / "hero.png"
    flag_img.write_bytes(b"\x89PNG\r\n\x1a\n")
    positional_img.write_bytes(b"\x89PNG\r\n\x1a\n")

    async def _capture(_request: object, **_kwargs: object) -> None:
        click.echo('{"ok": true}')

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = runner.invoke(
            video,
            [
                "i2v",
                str(positional_img),
                "--initial-frame",
                str(flag_img),
                "motion prompt",
                "--json",
            ],
        )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"ok": True}
    assert str(flag_img) in result.stderr
    assert str(positional_img) in result.stderr


def test_i2v_project_name_flag_reaches_the_request(tmp_path: Path) -> None:
    """#287: `--project-name` is the picker project-menu display-name override
    (the menu lists projects by NAME; unnamed projects show only creation
    timestamps) — it must land on the GenerateVideoRequest."""
    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    start = tmp_path / "hero.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = runner.invoke(
            video,
            ["i2v", str(start), "pan", "--project-name", "Chalkboard Spike"],
        )
    assert result.exit_code == 0, result.output
    assert captured["request"].project_name == "Chalkboard Spike"  # type: ignore[attr-defined]


def test_i2v_project_name_env_var(tmp_path: Path) -> None:
    """GFLOW_CLI_PROJECT_NAME is the env-var form of `--project-name`."""
    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    start = tmp_path / "hero.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = runner.invoke(
            video,
            ["i2v", str(start), "pan"],
            env={"GFLOW_CLI_PROJECT_NAME": "Env Given Name"},
        )
    assert result.exit_code == 0, result.output
    assert captured["request"].project_name == "Env Given Name"  # type: ignore[attr-defined]


def test_media_picker_metadata_ignores_unknown_and_unnamed_assets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy rows without a Flow name cannot become browser search terms."""
    from gflow_cli import cli_video

    class _FakeStore:
        def __enter__(self) -> _FakeStore:
            return self

        def __exit__(self, *_exc: object) -> bool:
            return False

    class _FakeRepo:
        def __init__(self, _store: object) -> None: ...

        def get_asset_by_flow_media_id(self, _profile: str, media_id: str) -> object:
            if media_id == "uuid-unnamed":
                return SimpleNamespace(
                    kind=AssetKind.IMAGE,
                    flow_project_id=None,
                    metadata_json={},
                    local_files=[],
                )
            return None

    monkeypatch.setattr(cli_video.DataStore, "open", staticmethod(lambda _p: _FakeStore()))
    monkeypatch.setattr(cli_video, "DataRepository", _FakeRepo)

    assert cli_video._media_picker_metadata(["uuid-unnamed", "uuid-unknown", None], "ffroliva") == (
        {},
        {},
        {},
    )


def test_media_picker_metadata_swallows_catalog_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli import cli_video

    def _boom(_path: object) -> object:
        raise OSError("catalog unavailable")

    monkeypatch.setattr(cli_video.DataStore, "open", staticmethod(_boom))

    assert cli_video._media_picker_metadata(["uuid-1"], "ffroliva") == ({}, {}, {})


def test_media_picker_metadata_resolves_names_per_uuid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each frame UUID carries its own catalog name and project id into picker search."""
    from gflow_cli import cli_video

    class _FakeStore:
        def __enter__(self) -> _FakeStore:
            return self

        def __exit__(self, *_exc: object) -> bool:
            return False

    class _FakeRepo:
        def __init__(self, _store: object) -> None: ...

        def get_asset_by_flow_media_id(self, profile: str, media_id: str) -> object:
            assert profile == "ffroliva"
            names = {
                "uuid-start": "Brass key on marble surface",
                "uuid-end": "Brass key on wooden bench",
            }
            name = names.get(media_id)
            return (
                None
                if name is None
                else SimpleNamespace(
                    kind=AssetKind.IMAGE,
                    flow_project_id="proj-1" if media_id == "uuid-start" else "proj-2",
                    metadata_json={"display_name": name},
                    local_files=[],
                )
            )

    monkeypatch.setattr(cli_video.DataStore, "open", staticmethod(lambda _p: _FakeStore()))
    monkeypatch.setattr(cli_video, "DataRepository", _FakeRepo)

    names, local_paths, project_ids = cli_video._media_picker_metadata(
        ["uuid-start", "uuid-end", "uuid-unknown", None], "ffroliva"
    )

    assert names == {
        "uuid-start": "Brass key on marble surface",
        "uuid-end": "Brass key on wooden bench",
    }
    assert local_paths == {}
    assert project_ids == {"uuid-start": "proj-1", "uuid-end": "proj-2"}


def test_media_picker_metadata_filters_non_images_and_stale_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from gflow_cli import cli_video

    valid = tmp_path / "frame.png"
    valid.write_bytes(b"\x89PNG\r\n\x1a\n")

    class _FakeStore:
        def __enter__(self) -> _FakeStore:
            return self

        def __exit__(self, *_exc: object) -> bool:
            return False

    def _asset(kind: AssetKind, path: Path) -> SimpleNamespace:
        return SimpleNamespace(
            kind=kind,
            flow_project_id=None,
            metadata_json={},
            local_files=[
                SimpleNamespace(
                    path=path,
                    storage_provider=None,
                    bytes=path.stat().st_size if path.is_file() else None,
                    sha256=(
                        hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
                    ),
                )
            ],
        )

    class _FakeRepo:
        def __init__(self, _store: object) -> None: ...

        def get_asset_by_flow_media_id(self, _profile: str, media_id: str) -> object:
            assets = {
                "uuid-image": _asset(AssetKind.IMAGE, valid),
                "uuid-mutated": SimpleNamespace(
                    kind=AssetKind.IMAGE,
                    flow_project_id=None,
                    metadata_json={},
                    local_files=[
                        SimpleNamespace(
                            path=valid,
                            storage_provider=None,
                            bytes=valid.stat().st_size,
                            sha256="0" * 64,
                        )
                    ],
                ),
                "uuid-stale": _asset(AssetKind.IMAGE, tmp_path / "missing.png"),
                "uuid-video": _asset(AssetKind.VIDEO, tmp_path / "clip.mp4"),
            }
            return assets.get(media_id)

    monkeypatch.setattr(cli_video.DataStore, "open", staticmethod(lambda _p: _FakeStore()))
    monkeypatch.setattr(cli_video, "DataRepository", _FakeRepo)

    assert cli_video._media_picker_metadata(
        ["uuid-image", "uuid-mutated", "uuid-stale", "uuid-video", None], "default"
    ) == ({}, {"uuid-image": (valid, hashlib.sha256(valid.read_bytes()).hexdigest())}, {})


def test_i2v_uuid_frame_gets_catalog_display_name(tmp_path: Path) -> None:
    """A media UUID carries its catalog name into the transport request."""
    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    uuid_ref = "d6f1927a-3eae-4626-bc90-9a6ea7637bab"
    recorded = tmp_path / "recorded-frame.png"
    content = b"\x89PNG\r\n\x1a\n"
    recorded.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
        patch(
            "gflow_cli.cli_video._media_picker_metadata",
            return_value=(
                {uuid_ref: "Brass key on marble surface"},
                {uuid_ref: (recorded, digest)},
                {},
            ),
        ) as names,
    ):
        result = runner.invoke(
            video,
            ["i2v", "--initial-frame", uuid_ref, "pan", "--project", "f6caf027-aaaa"],
        )
    assert result.exit_code == 0, result.output
    assert (  # type: ignore[attr-defined]
        captured["request"].start_image_ref_display_name == "Brass key on marble surface"
    )
    assert captured["request"].start_image_ref_local_path == recorded  # type: ignore[attr-defined]
    assert captured["request"].start_image_ref_local_sha256 == digest  # type: ignore[attr-defined]
    assert captured["request"].start_image_ref_id == uuid_ref  # type: ignore[attr-defined]
    assert uuid_ref in names.call_args.args[0]


def test_i2v_unnamed_uuid_preserves_identity_and_recorded_fallback(tmp_path: Path) -> None:
    """An unnamed UUID remains identity while its exact bytes remain fallback."""
    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    uuid_ref = "d6f1927a-3eae-4626-bc90-9a6ea7637bab"
    recorded = tmp_path / "recorded-frame.png"
    content = b"\x89PNG\r\n\x1a\n"
    recorded.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
        patch(
            "gflow_cli.cli_video._media_picker_metadata",
            return_value=({}, {uuid_ref: (recorded, digest)}, {}),
        ),
    ):
        result = runner.invoke(
            video,
            ["i2v", "--initial-frame", uuid_ref, "pan", "--project", "f6caf027-aaaa"],
        )

    assert result.exit_code == 0, result.output
    request = captured["request"]
    assert request.start_image is None  # type: ignore[attr-defined]
    assert request.start_image_ref_id == uuid_ref  # type: ignore[attr-defined]
    assert request.start_image_ref_local_path == recorded  # type: ignore[attr-defined]
    assert request.start_image_ref_local_sha256 == digest  # type: ignore[attr-defined]


def test_i2v_uuid_frame_marks_in_project_from_catalog(tmp_path: Path) -> None:
    """#1542: CLI marks Start/End UUID frames in_project when catalog project matches --project."""
    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    start_uuid = "11111111-1111-4111-8111-111111111111"
    end_uuid = "22222222-2222-4222-8222-222222222222"
    target_project = "f6caf027-aaaa-4111-8111-111111111111"
    other_project = "99999999-bbbb-4111-8111-111111111111"
    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
        patch(
            "gflow_cli.cli_video._media_picker_metadata",
            return_value=(
                {start_uuid: "Stone corridor", end_uuid: "Warm lamp"},
                {},
                {start_uuid: target_project, end_uuid: other_project},
            ),
        ),
    ):
        result = runner.invoke(
            video,
            [
                "i2v",
                "--initial-frame",
                start_uuid,
                "--end-frame",
                end_uuid,
                "pan",
                "--project",
                target_project,
            ],
        )
    assert result.exit_code == 0, result.output
    req = captured["request"]
    assert req.start_image_ref_in_project is True  # type: ignore[attr-defined]
    assert req.end_image_ref_in_project is False  # type: ignore[attr-defined]


def test_i2v_uncaptioned_uuid_frames_cli_routing_same_vs_cross_project(tmp_path: Path) -> None:
    """#2280: CLI allows uncaptioned same-project UUIDs (start/end/mixed/same) and refuses cross."""
    from gflow_cli.api.transports._mc_common import _unported_form, migrated_can_serve

    start_uuid = "11111111-1111-4111-8111-111111111111"
    end_uuid = "22222222-2222-4222-8222-222222222222"
    cap_uuid = "33333333-3333-4333-8333-333333333333"
    target_project = "f6caf027-aaaa-4111-8111-111111111111"
    other_project = "99999999-bbbb-4111-8111-111111111111"
    runner = CliRunner()

    def _invoke_i2v(
        args: list[str],
        display_names: dict[str, str],
        project_ids: dict[str, str],
    ) -> Any:
        captured: dict[str, Any] = {}

        async def _capture(request: Any, **_kwargs: Any) -> None:
            captured["request"] = request

        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._generate_and_report", new=_capture),
            patch(
                "gflow_cli.cli_video._media_picker_metadata",
                return_value=(display_names, {}, project_ids),
            ),
        ):
            result = runner.invoke(video, ["i2v", *args])
        assert result.exit_code == 0, result.output
        return captured["request"]

    proj_map = {start_uuid: target_project, end_uuid: target_project, cap_uuid: target_project}
    cap_map = {cap_uuid: "Warm lamp"}

    # Start+End both uncaptioned, mixed captioned/uncaptioned (both orders), and same UUID twice.
    for start_arg, end_arg in (
        (start_uuid, end_uuid),
        (start_uuid, cap_uuid),
        (cap_uuid, start_uuid),
        (start_uuid, start_uuid),
    ):
        req = _invoke_i2v(
            [
                "--initial-frame",
                start_arg,
                "--end-frame",
                end_arg,
                "pan",
                "--project",
                target_project,
            ],
            cap_map,
            proj_map,
        )
        assert req.start_image_ref_in_project is True
        assert req.end_image_ref_in_project is True
        assert _unported_form(req) is None
        assert migrated_can_serve(req, target_project) is True

    # Cross-project or uncatalogued UUID is still refused (exit 36).
    cross_req = _invoke_i2v(
        ["--initial-frame", start_uuid, "pan", "--project", target_project],
        {},
        {start_uuid: other_project},
    )
    assert cross_req.start_image_ref_in_project is False
    assert migrated_can_serve(cross_req, target_project) is False
    assert "not record in this --project" in (_unported_form(cross_req) or "")

    uncatalogued_req = _invoke_i2v(
        ["--initial-frame", start_uuid, "pan", "--project", target_project],
        {},
        {},
    )
    assert uncatalogued_req.start_image_ref_in_project is False
    assert migrated_can_serve(uncatalogued_req, target_project) is False
    assert "not record in this --project" in (_unported_form(uncatalogued_req) or "")


def test_i2v_no_image_raises_usage_error(tmp_path: Path) -> None:
    """Omitting both the positional IMAGE and --initial-frame is a usage error."""
    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
    ):
        # Single positional with no --initial-frame → prompt slot never filled → error
        result = runner.invoke(video, ["i2v", "some motion prompt"])
    assert result.exit_code != 0, result.output


def test_i2v_positional_image_nonexistent_raises_bad_parameter(tmp_path: Path) -> None:
    """Positional IMAGE that isn't a real file raises BadParameter."""
    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
    ):
        result = runner.invoke(video, ["i2v", "not_a_file.png", "motion prompt"])
    assert result.exit_code != 0, result.output
    assert "not_a_file.png" in result.output


def test_i2v_end_frame_flag(tmp_path: Path) -> None:
    """--end-frame sets end_image on the GenerateVideoRequest."""
    import asyncio

    from gflow_cli.cli_video import _I2VParams, _run_i2v

    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    start = tmp_path / "start.png"
    end = tmp_path / "end.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")
    end.write_bytes(b"\x89PNG\r\n\x1a\n")

    with patch("gflow_cli.cli_video._generate_and_report", new=_capture):
        asyncio.run(
            _run_i2v(
                profile_name="default",
                profile_dir=tmp_path,
                params=_I2VParams(
                    image=str(start), prompt="pan left", aspect="9:16", end_frame=str(end)
                ),
                out_dir=None,
            )
        )

    request = captured["request"]
    assert request.end_image == end  # type: ignore[attr-defined]


def test_i2v_end_image_deprecated_emits_warning(tmp_path: Path) -> None:
    """--end-image emits DeprecationWarning and is treated as --end-frame.

    warnings.warn fires synchronously in the Click handler body (before the
    run_with_handlers lambda), so catch_warnings captures it reliably.
    """
    import warnings

    start = tmp_path / "start.png"
    end = tmp_path / "end.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")
    end.write_bytes(b"\x89PNG\r\n\x1a\n")

    runner = CliRunner()
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video.run_with_handlers"),
        warnings.catch_warnings(record=True) as w,
    ):
        warnings.simplefilter("always")
        result = runner.invoke(
            video,
            ["i2v", str(start), "pan left", "--end-image", str(end)],
        )

    assert result.exit_code == 0, result.output
    deprecation_warnings = [x for x in w if issubclass(x.category, DeprecationWarning)]
    assert len(deprecation_warnings) >= 1, "expected at least one DeprecationWarning"
    assert any("--end-image" in str(x.message) for x in deprecation_warnings)
    assert any("--end-frame" in str(x.message) for x in deprecation_warnings)


def test_i2v_help_uses_initial_end_frame_wording() -> None:
    """Help text uses 'initial frame' / 'end frame'; must not contain 'start image'."""
    runner = CliRunner()
    result = runner.invoke(video, ["i2v", "--help"])
    assert result.exit_code == 0
    help_text = result.output.lower()
    assert "initial frame" in help_text
    assert "end frame" in help_text
    assert "start image" not in help_text
    assert "--initial-frame" in result.output
    assert "--end-frame" in result.output
    assert "--end-image" not in result.output  # deprecated flag is hidden


def test_t2v_help_shows_tool_option() -> None:
    from click.testing import CliRunner

    from gflow_cli.cli import main

    result = CliRunner().invoke(main, ["video", "t2v", "--help"])
    assert "--tool" in result.output
    assert "--expand" not in result.output


# ---------------------------------------------------------------------------
# --tool broaden (PR2 §8): i2v / r2v / chain.
# ---------------------------------------------------------------------------


def _tool_sentinel() -> object:
    from gflow_cli.tools.invocation import AppliedTool

    return AppliedTool(
        name="creative-director", version="1", model="gemini-2.5-flash", config_hash="z" * 64
    )


def test_i2v_run_threads_tool_provenance(tmp_path: Path) -> None:
    import asyncio

    from gflow_cli.cli_video import _I2VParams, _run_i2v

    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    start = tmp_path / "start.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")
    tool = _tool_sentinel()

    with patch("gflow_cli.cli_video._generate_and_report", new=_capture):
        asyncio.run(
            _run_i2v(
                profile_name="default",
                profile_dir=tmp_path,
                params=_I2VParams(
                    image=str(start),
                    prompt="EXPANDED",
                    aspect="9:16",
                    original_prompt="cat",
                    tool=tool,  # type: ignore[arg-type]
                ),
                out_dir=None,
            )
        )

    request = captured["request"]
    assert request.original_prompt == "cat"  # type: ignore[attr-defined]
    assert request.tool is tool  # type: ignore[attr-defined]


def test_r2v_run_threads_tool_provenance(tmp_path: Path) -> None:
    import asyncio

    from gflow_cli.cli_video import _run_r2v

    captured: dict[str, object] = {}

    async def _capture(request: object, **_kwargs: object) -> None:
        captured["request"] = request

    ref = tmp_path / "ref.png"
    ref.write_bytes(b"\x89PNG\r\n\x1a\n")
    tool = _tool_sentinel()

    with patch("gflow_cli.cli_video._generate_and_report", new=_capture):
        asyncio.run(
            _run_r2v(
                profile_name="default",
                profile_dir=tmp_path,
                prompt="EXPANDED",
                refs=(str(ref),),
                aspect="9:16",
                out_dir=None,
                model="omni-1.2-flash",
                original_prompt="cat",
                tool=tool,  # type: ignore[arg-type]
            )
        )

    request = captured["request"]
    assert request.original_prompt == "cat"  # type: ignore[attr-defined]
    assert request.tool is tool  # type: ignore[attr-defined]


def test_apply_tools_to_chain_links_rewrites_each_link(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli import cli_video
    from gflow_cli.chain import ChainLinkSpec

    def fake_apply(text, tool_specs, *, category, quiet):  # noqa: ANN001, ANN202
        assert category == "video"
        return f"X:{text}", text, "TOOLOBJ"

    monkeypatch.setattr(cli_video, "apply_tool_option", fake_apply)
    links = [ChainLinkSpec(prompt="a"), ChainLinkSpec(prompt="b")]
    out = cli_video._apply_tools_to_chain_links(links, ("creative-director",))
    assert [link.prompt for link in out] == ["X:a", "X:b"]
    assert [link.original_prompt for link in out] == ["a", "b"]
    assert all(link.tool == "TOOLOBJ" for link in out)


def test_tool_option_present_on_video_generation_commands() -> None:
    runner = CliRunner()
    for cmd in ("t2v", "i2v", "r2v", "chain"):
        result = runner.invoke(video, [cmd, "--help"])
        assert "--tool" in result.output, f"{cmd} --help missing --tool"


# ---------------------------------------------------------------------------
# --project flag (issue #233): parity with `image t2i`/`i2i`.
# ---------------------------------------------------------------------------


class TestVideoProjectFlag:
    """`--project <id>` threads project_id through to client.generate_video."""

    @pytest.mark.parametrize("omni12", [False, True])
    def test_t2v_threads_project_id_to_generate_and_report(
        self, tmp_path: Path, omni12: bool
    ) -> None:
        extra = ["--model", "omni-1.2-flash", "--duration", "15"] if omni12 else []
        captured: dict[str, object] = {}

        async def _capture(request: object, **kwargs: object) -> None:
            captured["request"] = request
            captured["kwargs"] = kwargs

        runner = CliRunner()
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._generate_and_report", new=_capture),
        ):
            result = runner.invoke(video, ["t2v", "a sunset", "--project", "PROJ123"] + extra)

        assert result.exit_code == 0, result.output
        assert captured["kwargs"]["project_id"] == "PROJ123"  # type: ignore[index]
        if omni12:
            assert captured["request"].model is VideoModel.OMNI_1_2_FLASH
            assert captured["request"].duration == 15

    @pytest.mark.parametrize("omni12", [False, True])
    def test_i2v_threads_project_id_to_generate_and_report(
        self, tmp_path: Path, omni12: bool
    ) -> None:
        extra = ["--model", "omni-1.2-flash", "--duration", "15"] if omni12 else []
        captured: dict[str, object] = {}

        async def _capture(request: object, **kwargs: object) -> None:
            captured["request"] = request
            captured["kwargs"] = kwargs

        start = tmp_path / "hero.png"
        start.write_bytes(b"\x89PNG\r\n\x1a\n")

        runner = CliRunner()
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._generate_and_report", new=_capture),
        ):
            result = runner.invoke(
                video,
                ["i2v", str(start), "slow push-in", "--project", "PROJ123"] + extra,
            )

        assert result.exit_code == 0, result.output
        assert captured["kwargs"]["project_id"] == "PROJ123"  # type: ignore[index]
        if omni12:
            assert captured["request"].model is VideoModel.OMNI_1_2_FLASH
            assert captured["request"].duration == 15

    @pytest.mark.parametrize("omni12", [False, True])
    def test_r2v_threads_project_id_to_generate_and_report(
        self, tmp_path: Path, omni12: bool
    ) -> None:
        extra = ["--model", "omni-1.2-flash", "--duration", "15"] if omni12 else []
        captured: dict[str, object] = {}

        async def _capture(request: object, **kwargs: object) -> None:
            captured["request"] = request
            captured["kwargs"] = kwargs

        ref = tmp_path / "armor.png"
        ref.write_bytes(b"\x89PNG\r\n\x1a\n")

        runner = CliRunner()
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._generate_and_report", new=_capture),
        ):
            result = runner.invoke(
                video,
                ["r2v", "knight walks forward", "--ref", str(ref), "--project", "PROJ123"] + extra,
            )

        assert result.exit_code == 0, result.output
        assert captured["kwargs"]["project_id"] == "PROJ123"  # type: ignore[index]
        if omni12:
            assert captured["request"].model is VideoModel.OMNI_1_2_FLASH
            assert captured["request"].duration == 15

    def test_t2v_without_project_passes_none(self, tmp_path: Path) -> None:
        """Omitting --project keeps the historical scratch-project behavior."""
        captured: dict[str, object] = {}

        async def _capture(request: object, **kwargs: object) -> None:
            captured["kwargs"] = kwargs

        runner = CliRunner()
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._generate_and_report", new=_capture),
        ):
            result = runner.invoke(video, ["t2v", "a sunset"])

        assert result.exit_code == 0, result.output
        assert captured["kwargs"]["project_id"] is None  # type: ignore[index]

    def test_t2v_forwards_project_id_to_client_generate_video(self, tmp_path: Path) -> None:
        """End-to-end: --project reaches FlowApiClient.generate_video(project_id=...)."""
        from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus

        saved = tmp_path / "test-uuid.mp4"
        saved.touch()
        stub_result = VideoResult(
            status=VideoStatus(media_id="m1", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=saved,
            project_id="PROJ123",
            flow_operation_id="o1",
        )

        fake_recorder = FakeVideoRecorder()
        generate_video_mock = AsyncMock(return_value=stub_result)

        async def fake_generate_video(**kwargs: object) -> object:
            if kwargs.get("on_started") is not None:
                import inspect

                started = VideoStarted(media_id="m1", project_id="PROJ123", flow_operation_id="o1")
                res = kwargs["on_started"](started)  # type: ignore[operator]
                if inspect.isawaitable(res):
                    await res
            return await generate_video_mock(**kwargs)

        runner = CliRunner()
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.data.recorder.OperationRecorder.open", return_value=fake_recorder),
            patch(
                "gflow_cli.api.client.FlowApiClient.__aenter__",
                new_callable=AsyncMock,
            ) as mock_enter,
            patch("gflow_cli.api.client.FlowApiClient.__aexit__", new_callable=AsyncMock),
        ):
            from gflow_cli.api.client import FlowApiClient

            fake_client = MagicMock(spec=FlowApiClient)

            fake_client.create_project = AsyncMock(
                return_value=ProjectInfo(project_id="p1", title="t")
            )
            fake_client.generate_video = fake_generate_video
            mock_enter.return_value = fake_client

            result = runner.invoke(video, ["t2v", "a sunset", "--project", "PROJ123"])

        assert result.exit_code == 0, result.output
        call = generate_video_mock.await_args
        assert call is not None
        assert call.kwargs["project_id"] == "PROJ123"

    def test_t2v_rejects_bad_project_id(self) -> None:
        runner = CliRunner()
        result = runner.invoke(video, ["t2v", "a cat", "--project", "bad/id"])
        assert result.exit_code == 2, result.output
        assert "project id" in result.output.lower()

    def test_project_help_text_present_on_video_generation_commands(self) -> None:
        runner = CliRunner()
        for cmd in ("t2v", "i2v", "r2v"):
            result = runner.invoke(video, [cmd, "--help"])
            assert "--project" in result.output, f"{cmd} --help missing --project"


# ---------------------------------------------------------------------------
# #287: i2v accepts an in-project asset UUID for --initial-frame/--end-frame.
# ---------------------------------------------------------------------------

_ASSET_UUID = "d6f1927a-3eae-4626-bc90-9a6ea7637bab"


class TestI2VAssetRef:
    def _invoke(self, tmp_path: Path, args: list[str]) -> tuple[object, dict[str, object]]:
        captured: dict[str, object] = {}

        async def _capture(request: object, **kwargs: object) -> None:
            captured["request"] = request
            captured["kwargs"] = kwargs

        runner = CliRunner()
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._generate_and_report", new=_capture),
        ):
            result = runner.invoke(video, args)
        return result, captured

    def test_uuid_initial_frame_becomes_ref_id(self, tmp_path: Path) -> None:
        result, captured = self._invoke(
            tmp_path, ["i2v", "--initial-frame", _ASSET_UUID, "slow push-in"]
        )
        assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
        request = captured["request"]
        assert request.start_image is None  # type: ignore[attr-defined]
        assert request.start_image_ref_id == _ASSET_UUID  # type: ignore[attr-defined]

    def test_uuid_positional_image_becomes_ref_id(self, tmp_path: Path) -> None:
        result, captured = self._invoke(tmp_path, ["i2v", _ASSET_UUID, "slow push-in"])
        assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
        assert captured["request"].start_image_ref_id == _ASSET_UUID  # type: ignore[attr-defined]

    def test_local_start_with_uuid_end_frame(self, tmp_path: Path) -> None:
        start = tmp_path / "hero.png"
        start.write_bytes(b"\x89PNG\r\n\x1a\n")
        result, captured = self._invoke(
            tmp_path, ["i2v", str(start), "pan left", "--end-frame", _ASSET_UUID]
        )
        assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
        request = captured["request"]
        assert request.start_image is not None  # type: ignore[attr-defined]
        assert request.end_image is None  # type: ignore[attr-defined]
        assert request.end_image_ref_id == _ASSET_UUID  # type: ignore[attr-defined]

    def test_nonexistent_path_still_usage_error(self, tmp_path: Path) -> None:
        result, _ = self._invoke(tmp_path, ["i2v", "--initial-frame", "no/such/file.png", "prompt"])
        assert result.exit_code == 2  # type: ignore[attr-defined]

    def test_nonexistent_end_frame_path_usage_error(self, tmp_path: Path) -> None:
        start = tmp_path / "hero.png"
        start.write_bytes(b"\x89PNG\r\n\x1a\n")
        result, _ = self._invoke(
            tmp_path, ["i2v", str(start), "prompt", "--end-frame", "no/such/file.png"]
        )
        assert result.exit_code == 2  # type: ignore[attr-defined]

    def test_deprecated_end_image_accepts_uuid(self, tmp_path: Path) -> None:
        start = tmp_path / "hero.png"
        start.write_bytes(b"\x89PNG\r\n\x1a\n")
        with pytest.warns(DeprecationWarning):
            result, captured = self._invoke(
                tmp_path, ["i2v", str(start), "prompt", "--end-image", _ASSET_UUID]
            )
        assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
        assert captured["request"].end_image_ref_id == _ASSET_UUID  # type: ignore[attr-defined]

    def test_deprecated_end_image_bad_value_names_end_image(self, tmp_path: Path) -> None:
        """#283 follow-up: the error must name the flag the user typed."""
        start = tmp_path / "hero.png"
        start.write_bytes(b"\x89PNG\r\n\x1a\n")
        with pytest.warns(DeprecationWarning):
            result, _ = self._invoke(
                tmp_path, ["i2v", str(start), "prompt", "--end-image", "no/such/file.png"]
            )
        assert result.exit_code == 2  # type: ignore[attr-defined]
        assert "--end-image" in result.output  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# `video batch` removal (Task 1, production-readiness-hardening): the stub
# never worked (always printed "not yet available" and exited 1). It must be
# gone from the Click group entirely — not just erroring a different way.
# ---------------------------------------------------------------------------


def test_video_help_does_not_advertise_batch() -> None:
    """`batch` must not be registered on the video Click group, and must not
    appear in `gflow video --help`'s output (registration-level check, not
    just a substring scan, so this can't false-positive on incidental prose)."""
    assert "batch" not in video.commands
    result = CliRunner().invoke(video, ["--help"])
    assert result.exit_code == 0
    assert "batch" not in result.output


def test_video_batch_is_rejected_before_profile_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    """`video batch` must be rejected by Click's own command routing (exit 2,
    "No such command") without ever reaching profile resolution.

    A tripwire on `_resolve_profile` (rather than merely asserting on the exit
    code) rules out the coincidental case where a still-registered stub fails
    for an unrelated reason (e.g. no profile configured) that happens to also
    exit 2.
    """

    def _must_not_run(*_a: object, **_k: object) -> str:
        raise AssertionError("_resolve_profile must not run for a removed command")

    monkeypatch.setattr("gflow_cli.cli_video._resolve_profile", _must_not_run)
    result = CliRunner().invoke(video, ["batch", "manifest.tsv"])
    assert result.exit_code == 2
    assert "No such command" in result.output


def test_image_batch_remains_a_leaf_command() -> None:
    """`gflow image batch` (the working manifest path, image_batch.py) must be
    completely unaffected by the video-batch stub removal."""
    from gflow_cli.cli_image import image

    result = CliRunner().invoke(image, ["batch", "--help"])
    assert result.exit_code == 0


class TestUiModeOption:
    """#299 PR-A: --ui-mode on the video commands. classic/auto thread through;
    agentic is rejected at the CLI edge (exit 2) — no agentic video driver
    exists, so exit 28's "retry may land it" remediation would mislead."""

    def test_t2v_ui_mode_classic_threads(self, tmp_path: Path) -> None:
        from gflow_cli.config import UiMode

        runner = CliRunner()
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._run_t2v", new_callable=AsyncMock) as mock_run,
        ):
            result = runner.invoke(video, ["t2v", "prompt", "--ui-mode", "classic"])
        assert result.exit_code == 0
        assert mock_run.call_args.kwargs["ui_mode"] is UiMode.CLASSIC

    def test_t2v_ui_mode_auto_threads(self, tmp_path: Path) -> None:
        from gflow_cli.config import UiMode

        runner = CliRunner()
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._run_t2v", new_callable=AsyncMock) as mock_run,
        ):
            result = runner.invoke(video, ["t2v", "prompt", "--ui-mode", "auto"])
        assert result.exit_code == 0
        assert mock_run.call_args.kwargs["ui_mode"] is UiMode.AUTO

    def test_t2v_ui_mode_agentic_rejected_pre_profile(self) -> None:
        runner = CliRunner()
        with (
            patch(
                "gflow_cli.cli_video._resolve_profile",
                side_effect=AssertionError("must reject before any profile work"),
            ),
            patch("gflow_cli.cli_video._run_t2v", new_callable=AsyncMock) as mock_run,
        ):
            result = runner.invoke(video, ["t2v", "prompt", "--ui-mode", "agentic"])
        assert result.exit_code == 2
        assert "agentic" in result.output
        mock_run.assert_not_awaited()

    def test_i2v_ui_mode_classic_threads(self, tmp_path: Path) -> None:
        from gflow_cli.config import UiMode

        img = tmp_path / "a.png"
        img.touch()
        runner = CliRunner()
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._run_i2v", new_callable=AsyncMock) as mock_run,
        ):
            result = runner.invoke(video, ["i2v", str(img), "motion", "--ui-mode", "classic"])
        assert result.exit_code == 0
        assert mock_run.call_args.kwargs["params"].ui_mode is UiMode.CLASSIC

    def test_i2v_ui_mode_agentic_rejected(self, tmp_path: Path) -> None:
        img = tmp_path / "a.png"
        img.touch()
        runner = CliRunner()
        with patch("gflow_cli.cli_video._run_i2v", new_callable=AsyncMock) as mock_run:
            result = runner.invoke(video, ["i2v", str(img), "motion", "--ui-mode", "agentic"])
        assert result.exit_code == 2
        assert "agentic" in result.output
        mock_run.assert_not_awaited()


class TestDurationCapabilityGuard:
    """Duration caps fail at the CLI edge before browser work."""

    @pytest.mark.parametrize("command", ["t2v", "i2v", "r2v"])
    @pytest.mark.parametrize("model", ["veo-lite", "veo-fast", "veo-quality", "veo-lite-lp"])
    def test_duration_10_on_a_veo_model_exits_2_with_the_reason(
        self, command: str, model: str, tmp_path: Path
    ) -> None:
        ref = tmp_path / "ref.png"
        ref.write_bytes(b"\x89PNG\r\n\x1a\n")
        extra = {
            "t2v": [],
            "i2v": ["--initial-frame", str(ref)],
            "r2v": ["--ref", str(ref)],
        }[command]
        result = CliRunner().invoke(
            video, [command, "a prompt", "--model", model, "--duration", "10", *extra]
        )
        assert result.exit_code == 2, result.output
        assert "caps at 8s" in result.output
        assert "duration 10 is only available for omni_1_2_flash" in result.output
        assert "Unexpected error" not in result.output
        assert model in result.output

    def test_duration_10_on_i2v_without_model_exits_2(self, tmp_path: Path) -> None:
        ref = tmp_path / "ref.png"
        ref.write_bytes(b"\x89PNG\r\n\x1a\n")
        result = CliRunner().invoke(
            video, ["i2v", "a prompt", "--initial-frame", str(ref), "--duration", "10"]
        )
        assert result.exit_code == 2, result.output
        assert "caps at 8s" in result.output
        assert "duration 10 is only available for omni_1_2_flash" in result.output
        assert "Unexpected error" not in result.output

    @pytest.mark.parametrize("duration", [4, 6, 8])
    def test_veo_duration_is_accepted_by_cli_preflight(self, duration: int, tmp_path: Path) -> None:
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._run_t2v", new_callable=AsyncMock) as mock_run,
        ):
            result = CliRunner().invoke(
                video,
                ["t2v", "a prompt", "--model", "veo-lite", "--duration", str(duration)],
            )
        assert result.exit_code == 0, result.output
        assert mock_run.call_args.kwargs["duration"] == duration
        assert "Unexpected error" not in result.output

    def test_duration_on_t2v_without_model_is_left_alone(self, tmp_path: Path) -> None:
        """Negative control: t2v with no ``--model`` must NOT be rejected here.

        t2v inherits Flow's sticky UI default, which gflow cannot know, so the
        effective model is genuinely unresolvable — guarding it would reject a
        run that may be perfectly valid. Only i2v has a gflow-side default to
        resolve. Without this, "resolve the default" could quietly grow into
        "assume veo-lite everywhere".
        """
        with (
            patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
            patch("gflow_cli.cli_video._run_t2v", new_callable=AsyncMock) as mock_run,
        ):
            result = CliRunner().invoke(video, ["t2v", "a prompt", "--duration", "8"])
        assert result.exit_code == 0, result.output
        assert mock_run.call_args.kwargs["duration"] == 8
        assert mock_run.call_args.kwargs["model"] is None
        assert "caps at" not in result.output
        assert "Unexpected error" not in result.output

    def test_duration_on_omni_flash_passes_the_guard(self, tmp_path: Path) -> None:
        """Negative control: the guard must not over-reject omni-flash, whose
        10s duration is valid. It should get past the guard and fail later
        on the missing frame instead."""
        result = CliRunner().invoke(
            video,
            [
                "i2v",
                "a prompt",
                "--initial-frame",
                str(tmp_path / "missing.png"),
                "--model",
                "omni-flash",
                "--duration",
                "8",
            ],
        )
        assert "caps at" not in result.output


@pytest.mark.parametrize("sub", ["t2v", "i2v", "r2v"])
def test_output_rejects_an_existing_directory_before_generating(tmp_path: Path, sub: str) -> None:
    """`-o <existing dir>` must fail at parse time, not after a paid generation.

    `relocate_video_output` calls `Path.replace()` onto the target, which raises
    `PermissionError: [WinError 5]` when the target is a directory. That happens
    AFTER Flow has rendered and billed the clip, so it surfaced as a bare
    "Unexpected error" exit 1 and left the paid mp4 orphaned under a UUID name at
    the repo root. Measured 2026-09-06 on a live r2v run: two clips billed, both
    unsaveable.

    Click checks `dir_okay=False` while parsing, so the run aborts at $0.
    """
    runner = CliRunner()
    outdir = tmp_path / "already-a-directory"
    outdir.mkdir()
    ref = tmp_path / "r.png"
    ref.write_bytes(b"\x89PNG\r\n\x1a\n")

    args = [sub, "a prompt", "-o", str(outdir)]
    if sub == "i2v":
        args += ["--initial-frame", str(ref)]
    if sub == "r2v":
        args += ["--ref", str(ref)]

    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
    ):
        result = runner.invoke(video, args)

    assert result.exit_code == 2, result.output
    assert "directory" in result.output.lower(), result.output


def test_i2v_omni12_end_frame_above_10s_is_a_usage_error_before_upload(tmp_path: Path) -> None:
    """#1178: exit 2 with the reason, and nothing reaches generation (no upload, no bill)."""
    start = tmp_path / "start.png"
    end = tmp_path / "end.png"
    start.write_bytes(b"\x89PNG\r\n\x1a\n")
    end.write_bytes(b"\x89PNG\r\n\x1a\n")
    called: list[object] = []

    async def _capture(request: object, **_k: object) -> None:
        called.append(request)

    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video._generate_and_report", new=_capture),
    ):
        result = CliRunner().invoke(
            video,
            [
                "i2v",
                str(start),
                "rise up",
                "--model",
                "omni-1.2-flash",
                "--duration",
                "12",
                "--end-frame",
                str(end),
            ],
        )
    assert result.exit_code == 2, result.output
    assert "end frame" in result.output and "1178" in result.output
    assert called == []


def test_i2v_rejects_gemini_id_before_rewriting_tool_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli import cli_video

    calls: list[str] = []

    def refuse(ids, *, route):
        calls.extend(ids)
        from gflow_cli.errors import ConfigurationError

        raise ConfigurationError(detail="Gemini media refused")

    monkeypatch.setattr(cli_video, "refuse_provider_media", refuse)
    monkeypatch.setattr(
        cli_video, "apply_tool_option", lambda *_a, **_kw: pytest.fail("prompt was rewritten")
    )
    result = CliRunner().invoke(
        video,
        ["i2v", "00000000-0000-4000-8000-0000000000aa", "move", "--tool", "creative-director"],
    )
    assert result.exit_code == 11, result.output
    assert "Gemini media refused" in result.output
    assert calls == ["00000000-0000-4000-8000-0000000000aa"]
