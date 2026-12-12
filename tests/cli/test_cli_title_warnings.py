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
from gflow_cli.observability import configure_logging
from tests.cli.fakes import FakeVideoRecorder

PROJECT = "11111111-1111-4111-8111-111111111111"
SCENE = "22222222-2222-4222-8222-222222222222"
MEDIA = "33333333-3333-4333-8333-333333333333"


def _project(unconfirmed: bool) -> ProjectInfo:
    """The project the client returns: Flow's own title, flagged when it is not the request."""
    return ProjectInfo(project_id=PROJECT, title="Flow default", title_unconfirmed=unconfirmed)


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
    client.create_project = AsyncMock(return_value=_project(unconfirmed))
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
    client.create_project.assert_awaited_once_with(title="Wanted")
    if fmt == "json":
        payload = json.loads(result.stdout)
        if unconfirmed:
            assert payload["warnings"] == _project(True).title_warnings()
        else:
            assert "warnings" not in payload
    else:
        line = describe_result_warning(_project(True).title_warnings()[0])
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
    def __init__(self, project: ProjectInfo, fail: Exception | None = None) -> None:
        self.project = project
        self.fail = fail

    async def __aenter__(self) -> _ExtendClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def create_project(self, **_kw: Any) -> ProjectInfo:
        return self.project

    async def extend_video_migrated(self, **kwargs: Any) -> Any:
        if self.fail is not None:
            raise self.fail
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
        "gflow_cli.cli_video.FlowApiClient", lambda **_kw: _ExtendClient(_project(unconfirmed))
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
        assert payload["warnings"] == _project(True).title_warnings()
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
    client.create_project = AsyncMock(return_value=_project(unconfirmed))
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
    request.count = 1
    request.model.value = "k"
    request.aspect = None
    request.resolution = None
    request.count = 1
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
        assert payload["warnings"] == _project(True).title_warnings()
    else:
        assert "warnings" not in payload


# --- #1804: a command that fails after creating its project still reports the title ---


_PRIVATE = "private-detail"


def _failure(unexpected: bool) -> Exception:
    """A gflow error, or (#1820) one gflow did not classify, whose text must stay private."""
    from gflow_cli.errors import FlowApiError

    return RuntimeError(f"browser gone {_PRIVATE}") if unexpected else FlowApiError("refused")


def _assert_failure_carries_the_warning(
    fmt: str, stdout: str, output: str, unexpected: bool = False
) -> None:
    if fmt == "json":
        payload = json.loads(stdout)  # the whole stdout: --json output is one document
        assert payload["status"] == "fail"
        assert payload["error"]["warnings"] == _project(True).title_warnings()
        if unexpected:
            assert payload["error"]["class"] == "UnexpectedError"
    else:
        line = describe_result_warning(_project(True).title_warnings()[0])
        assert line in " ".join(output.split())
        if unexpected:
            assert "Unexpected error." in output
    assert _PRIVATE not in output


@pytest.mark.parametrize("unexpected", [False, True], ids=["gflow", "unexpected"])
@pytest.mark.parametrize("fmt", ["json", "table"])
def test_t2v_failing_after_creating_its_project_still_reports_the_title(
    tmp_path: Path, fmt: str, unexpected: bool
) -> None:
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.cli import main

    client = MagicMock(spec=FlowApiClient)
    client.create_project = AsyncMock(return_value=_project(True))
    client.generate_video = AsyncMock(side_effect=_failure(unexpected))
    args = ["video", "t2v", "a sunset", "--model", "veo-fast", "--project-name", "Wanted"]
    args += ["--json"] if fmt == "json" else []
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.data.recorder.OperationRecorder.open", return_value=FakeVideoRecorder()),
        patch("gflow_cli.api.client.FlowApiClient.__aenter__", new_callable=AsyncMock) as enter,
        # A truthy __aexit__ would swallow the submit error.
        patch("gflow_cli.api.client.FlowApiClient.__aexit__", AsyncMock(return_value=False)),
    ):
        enter.return_value = client
        result = CliRunner().invoke(main, args)

    assert result.exit_code != 0, result.output
    _assert_failure_carries_the_warning(fmt, result.stdout, result.output, unexpected)


@pytest.mark.parametrize("fmt", ["json", "table"])
def test_extend_whose_catalog_write_fails_unexpectedly_still_reports_the_title(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], fmt: str
) -> None:
    """The extend finished; an error other than DataStoreError from recording it keeps the
    warning (#1804)."""
    from gflow_cli._cli_helpers import run_with_handlers
    from gflow_cli.cli_video import _extend_migrated_session

    monkeypatch.setattr(
        "gflow_cli.cli_video.FlowApiClient", lambda **_kw: _ExtendClient(_project(True))
    )
    monkeypatch.setattr(
        "gflow_cli.cli_video._record_migrated_extend",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError(f"catalog gone {_PRIVATE}")),
    )
    configure_logging()
    with pytest.raises(SystemExit):
        run_with_handlers(
            lambda: _extend_migrated_session(
                profile_name="p",
                profile_dir=tmp_path,
                media_id=MEDIA,
                prompt="go",
                aspect=None,
                output_file=tmp_path / "out.mp4",
                project_id=None,
                project_name="Wanted",
                as_json=fmt == "json",
                recorder=_Recorder(),  # type: ignore[arg-type]
            ),
            cli_command="video extend",
            as_json=fmt == "json",
            output_format=fmt,
        )
    out = capsys.readouterr().out
    _assert_failure_carries_the_warning(fmt, out, out, unexpected=True)


@pytest.mark.parametrize("unexpected", [False, True], ids=["gflow", "unexpected"])
@pytest.mark.parametrize("fmt", ["json", "table"])
def test_extend_failing_after_creating_its_project_still_reports_the_title(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fmt: str,
    unexpected: bool,
) -> None:
    from gflow_cli._cli_helpers import run_with_handlers
    from gflow_cli.cli_video import _extend_migrated_session

    failing = _ExtendClient(_project(True), fail=_failure(unexpected))
    monkeypatch.setattr("gflow_cli.cli_video.FlowApiClient", lambda **_kw: failing)
    configure_logging()  # logs on stderr, as the CLI sets them up
    with pytest.raises(SystemExit) as exited:
        run_with_handlers(
            lambda: _extend_migrated_session(
                profile_name="p",
                profile_dir=tmp_path,
                media_id=MEDIA,
                prompt="go",
                aspect=None,
                output_file=tmp_path / "out.mp4",
                project_id=None,
                project_name="Wanted",
                as_json=fmt == "json",
                recorder=_Recorder(),  # type: ignore[arg-type]
            ),
            cli_command="video extend",
            as_json=fmt == "json",
            output_format=fmt,
        )
    assert exited.value.code != 0
    out = capsys.readouterr().out
    _assert_failure_carries_the_warning(fmt, out, out, unexpected)


@pytest.mark.parametrize("unexpected", [False, True], ids=["gflow", "unexpected"])
@pytest.mark.parametrize("fmt", ["json", "table"])
def test_edit_failing_after_creating_its_project_still_reports_the_title(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fmt: str,
    unexpected: bool,
) -> None:
    from gflow_cli import cli_video_edit
    from gflow_cli._cli_helpers import run_with_handlers
    from gflow_cli.api.video import EditVideoRequest

    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.create_project = AsyncMock(return_value=_project(True))
    client.edit_video = AsyncMock(side_effect=_failure(unexpected))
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
    request.count = 1

    configure_logging()  # logs on stderr, as the CLI sets them up
    with pytest.raises(SystemExit) as exited:
        run_with_handlers(
            lambda: cli_video_edit._edit_and_report(  # pyright: ignore[reportPrivateUsage]
                request,
                profile_name="p",
                profile_dir=tmp_path,
                out_dir=None,
                output_file=None,
                as_json=fmt == "json",
                output_format=fmt,
                project_id=None,
                project_name="Wanted",
            ),
            cli_command="video edit",
            as_json=fmt == "json",
            output_format=fmt,
        )
    assert exited.value.code != 0
    out = capsys.readouterr().out
    _assert_failure_carries_the_warning(fmt, out, out, unexpected)


# --- #1804: the sequential image batch (`gflow run`, multi-prompt `image t2i`) ---


@pytest.mark.parametrize("unconfirmed", [True, False])
@pytest.mark.parametrize("command", ["run", "t2i"])
def test_image_batches_report_a_title_flow_did_not_keep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, unconfirmed: bool
) -> None:
    from gflow_cli.cli import main
    from tests.cli.test_cli_run import _patched_client_factory

    monkeypatch.setenv("GFLOW_CLI_PROFILE", "example-profile")
    client = _patched_client_factory()
    client.create_project = AsyncMock(return_value=_project(unconfirmed))
    out = tmp_path / "out"
    if command == "run":
        config = tmp_path / "flow.json"
        config.write_text(json.dumps({"prompts": [{"text": "p1"}]}), encoding="utf-8")
        args = ["run", "--config", str(config), "--output-dir", str(out)]
        module = "gflow_cli.cli_run"
    else:
        args = ["image", "t2i", "p1", "p2", "--project-name", "Wanted", "--out", str(out)]
        module = "gflow_cli.cli_image"
    with (
        patch("gflow_cli.image_batch.FlowApiClient", return_value=client),
        patch("gflow_cli.cli_run.FlowApiClient", return_value=client),
        patch(f"{module}._resolve_profile", return_value="example-profile"),
        patch(f"{module}._make_provider_dir", return_value=tmp_path / "profile"),
    ):
        result = CliRunner().invoke(main, args, catch_exceptions=False)

    assert result.exit_code == 0, result.output
    line = describe_result_warning(_project(True).title_warnings()[0])
    assert (line in " ".join(result.output.split())) is unconfirmed


def test_t2v_id_output_keeps_stdout_bare_and_warns_on_stderr(tmp_path: Path) -> None:
    """#1804: ``-o id`` prints only the media id; the title warning goes to stderr."""
    import inspect

    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.cli import main

    client = MagicMock(spec=FlowApiClient)
    client.create_project = AsyncMock(return_value=_project(True))
    client.generate_video = AsyncMock(return_value=_result(tmp_path))
    split = {"mix_stderr": False} if "mix_stderr" in inspect.signature(CliRunner).parameters else {}
    args = ["video", "t2v", "a sunset", "--model", "veo-fast", "--project-name", "Wanted"]
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.data.recorder.OperationRecorder.open", return_value=FakeVideoRecorder()),
        patch("gflow_cli.api.client.FlowApiClient.__aenter__", new_callable=AsyncMock) as enter,
        patch("gflow_cli.api.client.FlowApiClient.__aexit__", AsyncMock(return_value=False)),
    ):
        enter.return_value = client
        result = CliRunner(**split).invoke(main, [*args, "-o", "id"])

    assert result.exit_code == 0, result.output
    assert result.stdout == "m1\n"
    line = describe_result_warning(_project(True).title_warnings()[0])
    assert line in " ".join(result.stderr.split())


@pytest.mark.parametrize("fmt", ["json", "table"])
def test_t2v_failing_to_save_its_file_still_reports_the_title(tmp_path: Path, fmt: str) -> None:
    """#1820: the save step runs after the client closes; its failure keeps the warning."""
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.cli import main

    client = MagicMock(spec=FlowApiClient)
    client.create_project = AsyncMock(return_value=_project(True))
    client.generate_video = AsyncMock(return_value=_result(tmp_path))
    args = ["video", "t2v", "a sunset", "--model", "veo-fast", "--project-name", "Wanted"]
    args += ["--json"] if fmt == "json" else []
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.data.recorder.OperationRecorder.open", return_value=FakeVideoRecorder()),
        patch("gflow_cli.api.client.FlowApiClient.__aenter__", new_callable=AsyncMock) as enter,
        patch("gflow_cli.api.client.FlowApiClient.__aexit__", AsyncMock(return_value=False)),
        patch(
            "gflow_cli.cli_video._relocate_and_record_completed_video",
            side_effect=FileExistsError(f"blocker {_PRIVATE}"),
        ),
    ):
        enter.return_value = client
        result = CliRunner().invoke(main, args)

    assert result.exit_code == 1, result.output
    _assert_failure_carries_the_warning(fmt, result.stdout, result.output, unexpected=True)


@pytest.mark.parametrize("command", ["run", "t2i"])
def test_an_image_batch_that_raises_still_reports_the_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """#1820: an unclassified error out of the batch prints the collected warning, then raises."""
    from gflow_cli.cli import main
    from tests.cli.test_cli_run import _patched_client_factory

    monkeypatch.setenv("GFLOW_CLI_PROFILE", "example-profile")
    client = _patched_client_factory(
        image_for_prompt=AsyncMock(side_effect=RuntimeError(f"browser gone {_PRIVATE}"))
    )
    client.create_project = AsyncMock(return_value=_project(True))
    out = tmp_path / "out"
    if command == "run":
        config = tmp_path / "flow.json"
        config.write_text(json.dumps({"prompts": [{"text": "p1"}]}), encoding="utf-8")
        args = ["run", "--config", str(config), "--output-dir", str(out)]
        module = "gflow_cli.cli_run"
    else:
        args = ["image", "t2i", "p1", "p2", "--project-name", "Wanted", "--out", str(out)]
        module = "gflow_cli.cli_image"
    with (
        patch("gflow_cli.image_batch.FlowApiClient", return_value=client),
        patch("gflow_cli.cli_run.FlowApiClient", return_value=client),
        patch(f"{module}._resolve_profile", return_value="example-profile"),
        patch(f"{module}._make_provider_dir", return_value=tmp_path / "profile"),
    ):
        result = CliRunner().invoke(main, args)

    assert result.exit_code != 0, result.output
    line = describe_result_warning(_project(True).title_warnings()[0])
    assert line in " ".join(result.output.split())
