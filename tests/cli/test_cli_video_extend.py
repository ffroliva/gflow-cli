"""Tests for `gflow video extend` — the extend primitive at the CLI seam.

Driven through `CliRunner`, with the async runner patched so no browser, no
network and no credits are involved.

Two things are deliberately pinned as behaviour, not implementation detail,
because the predict council identified both as the difference between a safe
command and an expensive one:

* nothing is spent before the user has seen the cost, and
* `1:1` is refused at the Click boundary — Flow has no square extend model in
  either family, so accepting it could only ever produce a late failure.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main as cli
from gflow_cli.data.recorder import OperationRecorder

MEDIA = "b9458021-fc2d-4d95-ab53-cf844c6f1079"
PROJECT = "7d3d6bd9-a39f-4c2d-b772-146e73e539cf"


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_rejects_square_aspect_at_the_boundary(runner: CliRunner) -> None:
    """No SQUARE key exists in either extend family, so this can never succeed.
    Refusing in Click means it costs nothing and says so immediately."""
    result = runner.invoke(
        cli, ["video", "extend", MEDIA, "keep going", "--aspect", "1:1", "--yes"]
    )
    assert result.exit_code == 2
    assert "1:1" in result.output or "aspect" in result.output.lower()


def test_dry_run_spends_nothing(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    """--dry-run must not construct a client, let alone submit. The council's
    rule: the cost gate comes before anything billable exists."""
    called: list[str] = []

    def _boom(*_a: Any, **_k: Any) -> None:
        called.append("ran")
        raise AssertionError("dry-run must not reach the runner")

    monkeypatch.setattr("gflow_cli.cli_video.run_with_handlers", _boom)
    result = runner.invoke(
        cli, ["video", "extend", MEDIA, "keep going", "--project", PROJECT, "--dry-run"]
    )
    assert called == []
    assert result.exit_code == 0
    assert "extend" in result.output.lower()


def test_rejects_a_malformed_media_id(runner: CliRunner) -> None:
    """Fail before any network call rather than after a token has been minted."""
    result = runner.invoke(
        cli, ["video", "extend", "not-a-uuid", "keep going", "--yes", "--dry-run"]
    )
    assert result.exit_code != 0
    assert "uuid" in result.output.lower() or "invalid" in result.output.lower()


def test_help_names_the_cost_and_the_ceiling(runner: CliRunner) -> None:
    """`--help` is the only documentation most callers read. It must say that
    this spends credits and that a segment is 8s, because both drive the
    decision to run it."""
    result = runner.invoke(cli, ["video", "extend", "--help"])
    assert result.exit_code == 0
    low = result.output.lower()
    assert "credit" in low
    assert "8" in result.output


def test_resume_flag_exists_if_the_banner_promises_it(runner: CliRunner) -> None:
    """The interrupt banner tells the user to re-run with `--resume-from <id>`.
    A flag that is advertised but absent is worse than saying nothing, so the
    two must not drift apart."""
    result = runner.invoke(cli, ["video", "extend", "--help"])
    assert result.exit_code == 0
    assert "--resume-from" in result.output


def test_resume_requires_a_scene(runner: CliRunner) -> None:
    """Resuming means continuing an existing scene, so the id it takes is a
    scene id — the same one the banner prints."""
    result = runner.invoke(
        cli,
        [
            "video",
            "extend",
            MEDIA,
            "onwards",
            "--project",
            PROJECT,
            "--resume-from",
            "not-a-uuid",
            "--dry-run",
        ],
    )
    assert result.exit_code != 0


# --------------------------------------------------------------------------
# _extend_session — the orchestration between the CLI boundary and the client
# --------------------------------------------------------------------------


class _FakeScene:
    def __init__(self, scene_id: str, clips: list[Any] | None = None) -> None:
        self.scene_id = scene_id
        self.workflows = clips or []

    def to_concat_inputs(self) -> tuple[Any, ...]:
        return tuple(self.workflows)


class _FakeClient:
    """Stands in for FlowApiClient as an async context manager."""

    def __init__(self, listing: dict[str, Any]) -> None:
        self._listing = listing
        self.submitted: list[dict[str, Any]] = []
        self.concat_calls = 0
        self.downloads: list[str] = []
        self.created_scene = False
        self.scene_clips: list[Any] = []
        self.served = "labs"
        self.listed = False

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    def served_route(self, *, prefer_migrated: bool) -> str:
        return self.served

    async def capability_listing(self, _project_id: str) -> dict[str, Any]:
        self.listed = True
        return self._listing

    async def create_scene(self, *, project_id: str, workflow_ids: list[str]) -> _FakeScene:
        self.created_scene = True
        return _FakeScene("aaaaaaaa-0000-0000-0000-000000000000")

    async def get_scene_workflows(self, scene_id: str, *, project_id: str) -> _FakeScene:
        return _FakeScene(scene_id, list(self.scene_clips))

    async def extend_video(self, **kwargs: Any) -> Any:
        from gflow_cli.api.video_extend import ExtendStarted

        self.submitted.append(kwargs)
        n = len(self.submitted)
        return ExtendStarted(
            media_id=f"media-{n}",
            workflow_id=f"wf-{n}",
            model_key="veo_3_1_extension_lite",
            unit_cost=10,
        )

    async def poll_video_status(self, media_id: str, *, project_id: str) -> object:
        return object()

    async def concatenate_scene(self, inputs: Any, *, out_path: Any) -> Any:
        self.concat_calls += 1
        return out_path

    async def download_video(self, media_id: str, out_path: Path) -> Path:
        self.downloads.append(media_id)
        return out_path


def _listing_fixture() -> dict[str, Any]:
    import json as _json
    from pathlib import Path as _Path

    return _json.loads(
        (
            _Path(__file__).parents[1]
            / "api"
            / "fixtures"
            / "project_initial_data_extend_models.json"
        ).read_text(encoding="utf-8")
    )


@pytest.fixture
def _patched_client(monkeypatch: pytest.MonkeyPatch) -> _FakeClient:
    fake = _FakeClient(_listing_fixture())
    monkeypatch.setattr("gflow_cli.cli_video.FlowApiClient", lambda **_kw: fake)
    return fake


@pytest.mark.asyncio
async def test_session_creates_a_scene_and_chains(
    _patched_client: _FakeClient, tmp_path: Path
) -> None:
    """Flow's own UI creates the scene before extending into it, so we do too."""
    from gflow_cli.cli_video import _extend_session

    await _extend_session(
        profile_name="p",
        profile_dir=tmp_path,
        media_id=MEDIA,
        prompts=("a", "b"),
        segments=2,
        aspect="16:9",
        jitter_range=(0.0, 0.0),
        output_file=None,
        project_id=PROJECT,
        scene_id=None,
        seed=None,
        as_json=False,
        recorder=None,
    )
    assert _patched_client.created_scene
    assert len(_patched_client.submitted) == 2


@pytest.mark.asyncio
async def test_session_refuses_when_the_balance_cannot_finish_the_run(
    _patched_client: _FakeClient, tmp_path: Path
) -> None:
    """Stopping before segment 1 beats stopping at segment 6 holding a
    half-length video and a spent balance."""
    from gflow_cli.cli_video import _extend_session
    from gflow_cli.errors import ConfigurationError

    listing = _patched_client._listing
    listing["result"]["data"]["json"]["userData"]["credits"] = 5  # < 10 * 2

    with pytest.raises(ConfigurationError, match="insufficient credits"):
        await _extend_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompts=("a",),
            segments=2,
            aspect="16:9",
            jitter_range=(0.0, 0.0),
            output_file=None,
            project_id=PROJECT,
            scene_id=None,
            seed=None,
            as_json=False,
            recorder=None,
        )
    assert _patched_client.submitted == []


@pytest.mark.asyncio
@pytest.mark.parametrize("segments", [1, 2])
async def test_session_renders_when_output_is_given(
    _patched_client: _FakeClient, tmp_path: Path, segments: int
) -> None:
    # labs: the scene render is "original + N extensions" (KNOWN_ISSUES), even for N=1;
    # downloading the lone new segment would drop the source clip from --output.
    from gflow_cli.cli_video import _extend_session

    await _extend_session(
        profile_name="p",
        profile_dir=tmp_path,
        media_id=MEDIA,
        prompts=("a",),
        segments=segments,
        aspect="16:9",
        jitter_range=(0.0, 0.0),
        output_file=tmp_path / "out.mp4",
        project_id=PROJECT,
        scene_id=None,
        seed=None,
        as_json=False,
        recorder=None,
    )
    assert _patched_client.concat_calls == 1
    assert _patched_client.downloads == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("segments", "scene_id", "seed"), [(2, None, None), (1, MEDIA, None), (1, None, 7)]
)
async def test_an_unported_form_on_a_page_served_flow_google_com_is_exit_36(
    _patched_client: _FakeClient,
    tmp_path: Path,
    segments: int,
    scene_id: str | None,
    seed: int | None,
) -> None:
    # Default host `auto` routes an unported form to the labs arm; if Flow then serves
    # flow.google.com, the retired projectInitialData read would be exit 7. Refuse first.
    from gflow_cli.cli_video import _extend_session
    from gflow_cli.errors import FlowHostMigratedError
    from gflow_cli.json_output import exit_code_for

    _patched_client.served = "migrated"
    with pytest.raises(FlowHostMigratedError, match="not ported") as info:
        await _extend_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompts=("a",),
            segments=segments,
            aspect="16:9",
            jitter_range=(0.0, 0.0),
            output_file=None,
            project_id=PROJECT,
            scene_id=scene_id,
            seed=seed,
            as_json=False,
            recorder=None,
        )
    assert exit_code_for(info.value) == 36
    assert not _patched_client.listed and _patched_client.submitted == []


@pytest.mark.asyncio
async def test_session_requires_a_project(tmp_path: Path) -> None:
    """Extend must know which project owns MEDIA_ID before anything else."""
    from gflow_cli.cli_video import _run_extend
    from gflow_cli.errors import ConfigurationError

    with pytest.raises(ConfigurationError, match="--project is required"):
        await _run_extend(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompts=("a",),
            segments=1,
            aspect="16:9",
            jitter=None,
            output_file=None,
            project_id=None,
            scene_id=None,
            seed=None,
            as_json=False,
        )


# --------------------------------------------------------------------------
# Resume, recording, and the paths a partial run takes
# --------------------------------------------------------------------------


def _clip(position: int, media_id: str | None) -> SimpleNamespace:
    return SimpleNamespace(metadata=SimpleNamespace(position=position), media_id=media_id)


@pytest.fixture
def _chain_spy(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replaces run_extend_chain so the session's own decisions are visible
    without submitting anything."""
    from gflow_cli.api.extend_chain import ExtendChainResult

    seen: dict[str, Any] = {}

    async def _fake(_client: Any, **kwargs: Any) -> ExtendChainResult:
        seen.update(kwargs)
        on_submitted = kwargs.get("on_submitted")
        if on_submitted is not None:
            for started in seen.get("_emit", []):
                on_submitted(started)
        return seen.get(
            "_result",
            ExtendChainResult(scene_id=kwargs["scene_id"], completed_media_ids=["m1"]),
        )

    monkeypatch.setattr("gflow_cli.cli_video.run_extend_chain", _fake)
    return seen


@pytest.mark.asyncio
async def test_resume_appends_after_the_last_clip_not_at_its_count(
    _patched_client: _FakeClient, _chain_spy: dict[str, Any], tmp_path: Path
) -> None:
    """Positions go non-contiguous when clips are deleted in Flow's UI, so the
    next slot is `last position + 1` — `len(clips)` would collide with an
    occupied one. The seed is the scene's real tail, not the original media."""
    from gflow_cli.cli_video import _extend_session

    scene = "bbbbbbbb-0000-0000-0000-000000000000"
    _patched_client.scene_clips = [_clip(1, "first"), _clip(5, "tail-media")]

    await _extend_session(
        profile_name="p",
        profile_dir=tmp_path,
        media_id=MEDIA,
        prompts=("a",),
        segments=1,
        aspect="16:9",
        jitter_range=(0.0, 0.0),
        output_file=None,
        project_id=PROJECT,
        scene_id=scene,
        seed=None,
        as_json=False,
        recorder=None,
    )

    assert _chain_spy["start_position"] == 6
    assert _chain_spy["media_id"] == "tail-media"
    assert _chain_spy["scene_id"] == scene
    assert not _patched_client.created_scene


@pytest.mark.asyncio
async def test_a_failed_catalog_write_never_sinks_a_paid_segment(
    _patched_client: _FakeClient, _chain_spy: dict[str, Any], tmp_path: Path
) -> None:
    """Flow bills on acceptance. A DataStore failure at submit is logged and
    swallowed — the user has already paid for that segment."""
    from gflow_cli.api.video_extend import ExtendStarted
    from gflow_cli.cli_video import _extend_session
    from gflow_cli.errors import DataStoreError

    calls: list[str] = []

    class _Recorder:
        def record_started_extend(self, *, started: Any, **_kw: Any) -> None:
            calls.append(started.media_id)
            if len(calls) == 2:
                msg = "disk full"
                raise DataStoreError(msg)

    _chain_spy["_emit"] = [
        ExtendStarted(media_id="m1", workflow_id="w1", model_key="k", unit_cost=10),
        ExtendStarted(media_id="m2", workflow_id="w2", model_key="k", unit_cost=10),
    ]

    await _extend_session(
        profile_name="p",
        profile_dir=tmp_path,
        media_id=MEDIA,
        prompts=("a",),
        segments=2,
        aspect="16:9",
        jitter_range=(0.0, 0.0),
        output_file=None,
        project_id=PROJECT,
        scene_id=None,
        seed=None,
        as_json=False,
        recorder=_Recorder(),
    )

    assert calls == ["m1", "m2"]


@pytest.mark.asyncio
async def test_an_aborted_chain_does_not_exit_zero(
    _patched_client: _FakeClient, _chain_spy: dict[str, Any], tmp_path: Path
) -> None:
    """A run that abandoned paid work must surface its error, not look complete."""
    from gflow_cli.api.extend_chain import ExtendChainResult
    from gflow_cli.cli_video import _extend_session
    from gflow_cli.errors import ConfigurationError

    boom = ConfigurationError("refused at segment 2")
    _chain_spy["_result"] = ExtendChainResult(
        scene_id="s", completed_media_ids=["m1"], credits_spent=10, error=boom
    )

    with pytest.raises(ConfigurationError, match="refused at segment 2"):
        await _extend_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompts=("a",),
            segments=2,
            aspect="16:9",
            jitter_range=(0.0, 0.0),
            output_file=None,
            project_id=PROJECT,
            scene_id=None,
            seed=None,
            as_json=False,
            recorder=None,
        )


@pytest.mark.asyncio
async def test_json_mode_emits_exactly_one_document_when_the_chain_aborts(
    _patched_client: _FakeClient,
    _chain_spy: dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Re-raising in JSON mode would print a SECOND document and make
    json.loads(stdout) fail with "Extra data", so the payload is emitted once
    and the failure is carried by the exit code alone."""
    from gflow_cli.api.extend_chain import ExtendChainResult
    from gflow_cli.cli_video import _extend_session
    from gflow_cli.errors import GFlowError

    _chain_spy["_result"] = ExtendChainResult(
        scene_id="s",
        completed_media_ids=["m1"],
        credits_spent=10,
        error=GFlowError("refused", charged="yes", next_action="reconcile"),
    )

    with pytest.raises(SystemExit) as exit_info:
        await _extend_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompts=("a",),
            segments=2,
            aspect="16:9",
            jitter_range=(0.0, 0.0),
            output_file=None,
            project_id=PROJECT,
            scene_id=None,
            seed=None,
            as_json=True,
            recorder=None,
        )

    assert exit_info.value.code != 0
    payload = json.loads(capsys.readouterr().out)  # one document, or this raises
    assert payload["aborted"] is True
    assert payload["segments_completed"] == 1
    assert payload["credits_spent"] == 10
    # The video_result shape t2v/i2v emit, so one parser reads all three (#882, @stgmt).
    assert payload["status"] == "fail"
    assert payload["succeeded"] is False
    assert payload["media_id"] == "m1"
    assert payload["request"]["mode"] == "extend"
    # #1201: a billed segment exists, so the document says so (#1159 / #1178 class).
    assert (payload["charged"], payload["next_action"]) == ("yes", "reconcile")


@pytest.mark.parametrize("failure", ["credit_cap", "unavailable"])
def test_extend_json_uses_error_charge_and_action(
    failure: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from gflow_cli.api.extend_chain import ExtendChainResult
    from gflow_cli.cli_video_reporting import _emit_extend_json_payload
    from gflow_cli.errors import CreditCapExceededError, ExtendUnavailableError, GFlowError

    error: GFlowError
    if failure == "credit_cap":
        error = CreditCapExceededError(quoted=10, max_credits=5)
    else:
        error = ExtendUnavailableError("not offered")
    result = ExtendChainResult(scene_id="s", credits_spent=0, error=error)

    _emit_extend_json_payload({}, result, None, "model", "16:9", 1, None)
    payload = json.loads(capsys.readouterr().out)

    assert payload["charged"] == error.charged
    assert payload["next_action"] == error.resolved_next_action()


@pytest.mark.asyncio
async def test_in_flight_poll_value_error_stays_maybe_in_extend_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from structlog.testing import capture_logs

    from gflow_cli.api.extend_chain import run_extend_chain
    from gflow_cli.api.video_extend import ExtendStarted
    from gflow_cli.cli_video_reporting import _emit_extend_json_payload

    class _PollValueError:
        async def extend_video(self, **_kwargs: Any) -> ExtendStarted:
            return ExtendStarted("media-1", "wf-1", "model", 10)

        async def poll_video_status(self, media_id: str, **_kwargs: Any) -> Any:
            raise ValueError("unexpected status shape")

    with capture_logs():
        result = await run_extend_chain(
            _PollValueError(), media_id=MEDIA, project_id=PROJECT, scene_id="s", prompts=["go"]
        )
        _emit_extend_json_payload({}, result, None, "model", "16:9", 1, None)
    payload = json.loads(capsys.readouterr().out)

    assert (payload["charged"], payload["next_action"]) == ("maybe", "reconcile")


# --------------------------------------------------------------------------
# flow.google.com arm (#882 takeover): route chosen before any browser
# --------------------------------------------------------------------------

SCENE = "cccccccc-0000-4000-8000-000000000000"


@pytest.fixture
def _host(monkeypatch: pytest.MonkeyPatch) -> Any:
    from gflow_cli.config import reset_settings

    def set_host(value: str | None) -> None:
        if value is None:
            monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
        else:
            monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", value)
        reset_settings()

    yield set_host
    reset_settings()


@pytest.fixture
def _run_spy(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    async def _fake(**kwargs: Any) -> None:
        seen.update(kwargs)

    monkeypatch.setattr("gflow_cli.cli_video._run_extend", _fake)
    monkeypatch.setattr("gflow_cli.cli_video._make_provider_dir", lambda _p: Path("."))
    monkeypatch.setattr("gflow_cli.cli_video._resolve_profile", lambda _p: "p")
    return seen


@pytest.mark.parametrize(
    "extra",
    [
        ["-n", "2"],
        ["--scene", SCENE],
        ["--resume-from", SCENE],
        ["--seed", "7"],
    ],
)
def test_unported_forms_exit_36_before_anything_on_flow_google_com(
    runner: CliRunner, _host: Any, _run_spy: dict[str, Any], extra: list[str]
) -> None:
    _host("flow.google.com")
    result = runner.invoke(
        cli, ["video", "extend", MEDIA, "go", "--project", PROJECT, "--yes", *extra]
    )
    assert result.exit_code == 36, result.output
    assert _run_spy == {}  # no client, no browser
    assert "Extend plan" not in result.output


@pytest.mark.parametrize(
    ("host", "extra", "migrated"),
    [
        (None, [], True),  # auto: the default host serves a single segment
        ("flow.google.com", [], True),
        ("labs.google", [], False),  # the kill switch keeps the labs arm
        # auto + unported form: the labs arm, which refuses (exit 36) once the page
        # shows Flow served flow.google.com — see the session test above.
        (None, ["-n", "2"], False),
    ],
)
def test_the_arm_is_chosen_before_the_browser(
    runner: CliRunner,
    _host: Any,
    _run_spy: dict[str, Any],
    host: str | None,
    extra: list[str],
    migrated: bool,
) -> None:
    _host(host)
    result = runner.invoke(
        cli, ["video", "extend", MEDIA, "go", "--project", PROJECT, "--yes", *extra]
    )
    assert result.exit_code == 0, result.output
    assert _run_spy["migrated"] is migrated
    assert _run_spy["aspect"] is None  # no hidden 9:16 sent to the migrated arm


def test_the_migrated_plan_describes_pre_submit_quote(runner: CliRunner, _host: Any) -> None:
    _host("flow.google.com")
    result = runner.invoke(
        cli,
        [
            "video",
            "extend",
            MEDIA,
            "go",
            "--project",
            PROJECT,
            "--duration",
            "6",
            "--max-credits",
            "20",
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())  # Rich wraps at the terminal width
    assert "pre-submit credit quote" in flat
    assert "6s" in flat
    assert "grows the source clip in place" in flat
    assert "Flow bills 8s" not in flat  # the length is the key's, not a fixed Veo 8 s


def test_cli_accepts_local_video_duration_refs_and_credit_cap(
    runner: CliRunner, _host: Any, _run_spy: dict[str, Any], tmp_path: Path
) -> None:
    _host("flow.google.com")
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    result = runner.invoke(
        cli,
        [
            "video",
            "extend",
            str(clip),
            "camera rises",
            "--duration",
            "6",
            "--ref",
            str(ref),
            "--max-credits",
            "20",
            "--yes",
        ],
    )
    assert result.exit_code == 0, result.output
    assert _run_spy["migrated"] is True
    assert _run_spy["source_video"] == clip.resolve()
    assert _run_spy["duration"] == 6
    assert _run_spy["refs"] == (ref.resolve(),)
    assert _run_spy["max_credits"] == 20


def test_cli_rejects_more_than_three_refs_at_boundary(
    runner: CliRunner, _host: Any, tmp_path: Path
) -> None:
    _host("flow.google.com")
    refs = []
    for i in range(4):
        p = tmp_path / f"r{i}.png"
        p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
        refs.extend(["--ref", str(p)])
    result = runner.invoke(
        cli, ["video", "extend", MEDIA, "go", "--project", PROJECT, *refs, "--yes"]
    )
    assert result.exit_code == 2
    assert "3" in result.output


@pytest.mark.parametrize("bad_dur", ["2", "11"])
def test_cli_rejects_out_of_range_duration(runner: CliRunner, _host: Any, bad_dur: str) -> None:
    _host("flow.google.com")
    result = runner.invoke(
        cli,
        ["video", "extend", MEDIA, "go", "--project", PROJECT, "--duration", bad_dur, "--yes"],
    )
    assert result.exit_code == 2


def test_cli_refuses_migrated_only_extend_options_on_labs_host(
    runner: CliRunner, _host: Any, _run_spy: dict[str, Any], tmp_path: Path
) -> None:
    _host("labs.google")
    clip = tmp_path / "local.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    result = runner.invoke(cli, ["video", "extend", str(clip), "go", "--duration", "5", "--yes"])
    assert result.exit_code == 36
    assert _run_spy == {}


def test_migrated_payload_reports_quoted_credits_and_uploaded_source_length() -> None:
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_extend import ExtendOutcome
    from gflow_cli.cli_video_reporting import _migrated_extend_payload

    uploaded_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    record = GenerationRecord(
        workflow_id="wf-up",
        project_id=PROJECT,
        media_id=uploaded_id,
        status=3,
    )
    outcome = ExtendOutcome(
        record=record,
        video=None,
        model_key="macaron_cookie_extend_5s",
        aspect="16:9",
        scene_id=None,
        quoted_credits=15,
        source_media_id=uploaded_id,
    )
    payload = _migrated_extend_payload(
        outcome,
        "out.mp4",
        profile_name="p",
        media_id="/tmp/clip.mp4",
        project_id=PROJECT,
        aspect=None,
    )
    assert payload["quoted_credits"] == 15
    assert payload["credits_spent"] is None  # a pre-submit quote is not a final charge
    assert payload["seconds_added"] == 5
    assert payload["seconds_billed"] == 5


class _MigratedClient:
    def __init__(self, *, done: bool, media: str = "new-media") -> None:
        self.done = done
        self.media = media  # MEDIA = Flow grew the source in place (#1184)
        self.calls: list[dict[str, Any]] = []

    async def __aenter__(self) -> _MigratedClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def extend_video_migrated(self, **kwargs: Any) -> Any:
        from gflow_cli.api.transports.batchexecute import GenerationRecord
        from gflow_cli.api.transports.migrated_extend import ExtendOutcome
        from gflow_cli.api.video_extend import ExtendStarted

        self.calls.append(kwargs)
        kwargs["on_started"](
            ExtendStarted(media_id=self.media, workflow_id="new-wf", model_key="k"), "16:9"
        )
        record = GenerationRecord(
            workflow_id="new-wf",
            project_id=PROJECT,
            media_id=self.media,
            status=3 if self.done else 4,
            video_url=None,
            poster_url=None,
            size_bytes=None,
        )
        outcome = ExtendOutcome(
            record=record, video=None, model_key="k", aspect="16:9", scene_id=SCENE
        )
        return outcome, (kwargs["out_path"] if self.done else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("done", [True, False])
async def test_the_migrated_session_reports_one_video_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    done: bool,
) -> None:
    from gflow_cli.cli_video import _extend_migrated_session

    fake = _MigratedClient(done=done)
    monkeypatch.setattr("gflow_cli.cli_video.FlowApiClient", lambda **_kw: fake)
    rows: list[tuple[str, str]] = []

    class _Recorder:
        record_migrated_extend = OperationRecorder.record_migrated_extend
        _note_ui_run = OperationRecorder._note_ui_run  # pyright: ignore[reportPrivateUsage]
        repository = SimpleNamespace(note_asset_ui_run=lambda *a, **k: None)

        def record_started_extend(self, *, started: Any, aspect: str, **_kw: Any) -> None:
            rows.append((started.media_id, aspect))

        def record_completed_video(self, *args: Any, **_kw: Any) -> None:
            pass

    async def _go() -> None:
        await _extend_migrated_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompt="go",
            aspect=None,
            output_file=tmp_path / "out.mp4",
            project_id=PROJECT,
            as_json=True,
            recorder=_Recorder(),  # type: ignore[arg-type]
        )

    if done:
        await _go()
    else:
        with pytest.raises(SystemExit) as info:
            await _go()
        assert info.value.code != 0
    payload = json.loads(capsys.readouterr().out)  # exactly one document
    assert payload["succeeded"] is done
    if not done:  # #1201: the clip was submitted, so its outcome needs settling
        assert (payload["charged"], payload["next_action"]) == ("maybe", "reconcile")
    assert payload["media_id"] == "new-media"
    assert payload["request"]["mode"] == "extend"
    assert payload["scene_id"] == SCENE
    assert rows == [("new-media", "16:9")]  # recorded at submit, with the page's aspect
    assert fake.calls[0]["aspect"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("done", [True, False])
async def test_an_in_place_session_notes_the_clip_only_after_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, done: bool
) -> None:
    """#1184: the submit hook is told the source id (so it can skip the in-place clip),
    and the extend note lands only once Flow reports the clip done."""
    from gflow_cli.cli_video import _extend_migrated_session

    fake = _MigratedClient(done=done, media=MEDIA)
    monkeypatch.setattr("gflow_cli.cli_video.FlowApiClient", lambda **_kw: fake)
    sources: list[str | None] = []
    notes: list[tuple[Any, ...]] = []
    settled: list[str] = []

    class _Recorder:
        record_migrated_extend = OperationRecorder.record_migrated_extend
        _note_ui_run = OperationRecorder._note_ui_run  # pyright: ignore[reportPrivateUsage]
        repository = SimpleNamespace(
            settle_pending_asset=lambda *a: settled.append(a[1]),  # a failed run settles it
            note_asset_ui_run=lambda *a, **k: None,
        )

        def record_started_extend(self, *, source_media_id: str | None, **_kw: Any) -> None:
            sources.append(source_media_id)

        def record_extended_in_place(
            self, *args: Any, local_path: Path | None = None, **_kw: Any
        ) -> bool:
            notes.append(args)
            return True  # the clip is catalogued

    with pytest.raises(SystemExit) if not done else contextlib.nullcontext():
        await _extend_migrated_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompt="go",
            aspect=None,
            output_file=tmp_path / "out.mp4",
            project_id=PROJECT,
            as_json=True,
            recorder=_Recorder(),  # type: ignore[arg-type]
        )
    assert sources == [MEDIA]
    assert notes == ([("p", MEDIA, "new-wf", "k")] if done else [])  # profile, id, workflow, key
    assert settled == ([] if done else [MEDIA])


@pytest.mark.asyncio
async def test_a_same_day_rerun_does_not_overwrite_the_default_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#1184: an in-place extend keeps the source id, so the default
    ``<date>/<media_id>_extend.mp4`` repeats for every extend of that clip. An earlier
    run's file there must survive; the first run of the day keeps the plain name."""
    from datetime import date

    from gflow_cli.cli_video import _extend_migrated_session

    monkeypatch.setattr(
        "gflow_cli.cli_video.get_settings",
        lambda: SimpleNamespace(output_dir=tmp_path, browser_visibility="auto"),
    )
    day = tmp_path / "videos" / date.today().isoformat()
    plain = day / f"{MEDIA}_extend.mp4"

    async def _run() -> Path:
        fake = _MigratedClient(done=True, media=MEDIA)
        monkeypatch.setattr("gflow_cli.cli_video.FlowApiClient", lambda **_kw: fake)
        await _extend_migrated_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompt="go",
            aspect=None,
            output_file=None,
            project_id=PROJECT,
            as_json=True,
            recorder=None,
        )
        return fake.calls[0]["out_path"]

    assert await _run() == plain
    day.mkdir(parents=True)
    plain.write_bytes(b"earlier extend")
    second = await _run()
    assert second != plain
    assert second.parent == day
    assert second.name.startswith(f"{MEDIA}_extend-") and second.suffix == ".mp4"
    assert plain.read_bytes() == b"earlier extend"


@pytest.mark.parametrize(
    ("key", "media", "added", "billed"),
    [
        ("macaron_cookie_extend_4s", MEDIA, 4, 4),  # in place: the key names its length
        ("macaron_cookie_extend", MEDIA, None, None),  # in place, no token: unknown
        (None, MEDIA, None, None),  # in place, key unread: unknown, not Veo's 7/8
        ("veo_3_1_extension_lite", "new-media", 7, 8),  # a separate Veo segment
        ("macaron_cookie_extend_4s", "new-media", 7, 8),  # separate segment: name ignored
    ],
)
def test_the_migrated_payload_reports_the_length_by_identity(
    key: str | None, media: str, added: int | None, billed: int | None
) -> None:
    """#1184: "in place" is the returned id being the source's, not the key's name. An
    in-place extend reads its length from the key's ``_<n>s`` token (+3.9 s measured for
    ``_4s``) or reports it unknown; a separate segment keeps the measured 7 s / 8 s."""
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_extend import ExtendOutcome
    from gflow_cli.cli_video_reporting import _migrated_extend_payload

    record = GenerationRecord(
        workflow_id="wf",
        project_id=PROJECT,
        media_id=media,
        status=3,
        video_url=None,
        poster_url=None,
        size_bytes=None,
    )
    outcome = ExtendOutcome(record=record, video=None, model_key=key, aspect="9:16", scene_id=None)
    payload = _migrated_extend_payload(
        outcome, "out.mp4", profile_name="p", media_id=MEDIA, project_id=PROJECT, aspect=None
    )
    assert (payload["seconds_added"], payload["seconds_billed"]) == (added, billed)
    assert payload["request"]["duration"] == added


def test_a_failed_migrated_extend_names_flows_error() -> None:
    """#1111: the extend reads the same failed record, so both its ``--json`` result and
    its raised error name Flow's code and text instead of the bare status."""
    from io import StringIO

    from rich.console import Console

    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_extend import ExtendOutcome
    from gflow_cli.cli_video_reporting import _migrated_extend_payload, _report_migrated_extend
    from gflow_cli.errors import FlowApiError

    flow_error = "Flow failed the generation (code 13): Generation job finished with state: FAILED"
    record = GenerationRecord(
        workflow_id="wf",
        project_id=PROJECT,
        media_id="new-media",
        status=4,
        error_code=13,
        error_message="Generation job finished with state: FAILED",
    )
    outcome = ExtendOutcome(record=record, video=None, model_key="k", aspect="16:9", scene_id=None)
    common: dict[str, Any] = {
        "profile_name": "p",
        "media_id": MEDIA,
        "project_id": PROJECT,
        "aspect": None,
    }
    assert _migrated_extend_payload(outcome, None, **common)["error_message"] == flow_error
    with pytest.raises(FlowApiError) as info:
        _report_migrated_extend(
            outcome, None, as_json=False, console=Console(file=StringIO()), **common
        )
    assert flow_error in str(info.value)
    assert "may have been billed" in str(info.value)


@pytest.mark.parametrize("output_format", ["table", "id"])
def test_a_failed_video_prints_flows_error_text_literally(
    output_format: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """#1111: Flow's error text reaches Rich; a ``[/x]`` in it must print, not raise."""
    from io import StringIO

    from rich.console import Console

    from gflow_cli.api.video import VideoResult, VideoStatus
    from gflow_cli.cli_video_reporting import _emit_video_result

    text = "Flow failed the generation (code 13): bad [/x] tag"
    result = VideoResult(
        status=VideoStatus(
            media_id="m", status="MEDIA_GENERATION_STATUS_FAILED", error_message=text
        ),
        local_path=None,
    )
    out = StringIO()
    with pytest.raises(SystemExit):
        _emit_video_result(
            "video t2v", None, result, output_format, False, Console(file=out, width=200)
        )
    assert text in out.getvalue() + capsys.readouterr().err


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("macaron_cookie_extend_4s", 4),
        ("macaron_cookie_extend_4s_low_priority", 4),  # `s_` is no word boundary
        ("macaron_cookie_extend_12s", 12),
        ("macaron_cookie_extend_4sx", None),  # not a length token
        (None, None),
    ],
)
def test_the_extend_seconds_token_is_read_from_any_omni_key(
    key: str | None, expected: int | None
) -> None:
    from gflow_cli.api.transports.migrated_extend import extend_key_seconds

    assert extend_key_seconds(key) == expected


def test_json_mode_prints_no_human_plan(runner: CliRunner) -> None:
    """The plan preamble on stdout corrupted the JSON document (#882, @stgmt)."""
    result = runner.invoke(
        cli, ["video", "extend", MEDIA, "go", "--project", PROJECT, "--dry-run", "--json"]
    )
    assert result.exit_code == 0
    assert "Extend plan" not in result.output


@pytest.mark.asyncio
async def test_the_store_is_closed_even_when_the_session_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stray handle blocks a later `gflow data` call in the same process on
    Windows, so the close has to survive the failure path too."""
    from gflow_cli.cli_video import _run_extend

    closed: list[bool] = []

    class _Store:
        def close(self) -> None:
            closed.append(True)

    # This test isolates session cleanup; the provider guard has its own catalog lookup.
    monkeypatch.setattr("gflow_cli.cli_video.refuse_provider_media", lambda *_a, **_kw: None)
    monkeypatch.setattr("gflow_cli.cli_video.DataStore.open", lambda _p: _Store())
    monkeypatch.setattr("gflow_cli.cli_video.DataRepository", lambda _s: object())
    monkeypatch.setattr("gflow_cli.cli_video.OperationRecorder", lambda *_a, **_kw: object())

    async def _boom(**_kw: Any) -> None:
        msg = "browser died"
        raise RuntimeError(msg)

    monkeypatch.setattr("gflow_cli.cli_video._extend_session", _boom)

    with pytest.raises(RuntimeError, match="browser died"):
        await _run_extend(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompts=("a",),
            segments=1,
            aspect="16:9",
            jitter=None,
            output_file=None,
            project_id=PROJECT,
            scene_id=None,
            seed=None,
            as_json=False,
        )

    assert closed == [True]


@pytest.mark.asyncio
async def test_an_unavailable_catalog_does_not_block_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The catalog is a convenience, never a gate."""
    from gflow_cli.cli_video import _run_extend
    from gflow_cli.errors import DataStoreError

    def _unavailable(_path: Any) -> None:
        msg = "locked"
        raise DataStoreError(msg)

    monkeypatch.setattr("gflow_cli.cli_video.DataStore.open", _unavailable)

    seen: dict[str, Any] = {}

    async def _session(**kwargs: Any) -> None:
        seen.update(kwargs)

    monkeypatch.setattr("gflow_cli.cli_video._extend_session", _session)

    await _run_extend(
        profile_name="p",
        profile_dir=tmp_path,
        media_id=MEDIA,
        prompts=("a",),
        segments=1,
        aspect="16:9",
        jitter=None,
        output_file=None,
        project_id=PROJECT,
        scene_id=None,
        seed=None,
        as_json=False,
    )

    assert seen["recorder"] is None


@pytest.mark.asyncio
async def test_a_media_id_no_workflow_owns_names_the_project_flag(
    _patched_client: _FakeClient, _chain_spy: dict[str, Any], tmp_path: Path
) -> None:
    """A scene can only be created from the workflow that owns the media, so a
    media id from another project fails here — and the message says which flag
    to fix rather than surfacing later as an opaque scene error."""
    from gflow_cli.cli_video import _extend_session
    from gflow_cli.errors import ConfigurationError

    stranger = "00000000-dead-4000-8000-000000000000"

    with pytest.raises(ConfigurationError, match="no workflow owns it"):
        await _extend_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=stranger,
            prompts=("a",),
            segments=1,
            aspect="16:9",
            jitter_range=(0.0, 0.0),
            output_file=None,
            project_id=PROJECT,
            scene_id=None,
            seed=None,
            as_json=False,
            recorder=None,
        )

    assert not _patched_client.created_scene


def test_declining_the_confirmation_submits_nothing(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without --yes the cost prompt is the last gate, and answering no must
    abort before a profile is resolved or a browser is opened."""
    called: list[object] = []
    monkeypatch.setattr("gflow_cli.cli_video._run_extend", lambda **kw: called.append(kw))
    monkeypatch.setattr("gflow_cli._cli_helpers._stdin_is_terminal", lambda: True)

    result = runner.invoke(
        cli,
        ["video", "extend", MEDIA, "a wave recedes", "--project", PROJECT],
        input="n\n",
    )

    assert result.exit_code != 0
    assert called == []


@pytest.mark.parametrize("as_json", [False, True])
def test_off_a_terminal_without_yes_refuses_before_submitting(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, as_json: bool
) -> None:
    """A script or agent has no one to answer the prompt: refuse with exit 2
    instead of a bare ``Aborted!`` (exit 1) or an answer read from stdin."""
    called: list[object] = []
    monkeypatch.setattr("gflow_cli.cli_video._run_extend", lambda **kw: called.append(kw))
    monkeypatch.setattr("gflow_cli._cli_helpers._stdin_is_terminal", lambda: False)
    monkeypatch.setattr("gflow_cli.cli_video._resolve_profile", lambda _p: "p")
    monkeypatch.setattr("gflow_cli.cli_video._make_provider_dir", lambda _p: Path("."))
    args = ["video", "extend", MEDIA, "a wave recedes", "--project", PROJECT]

    result = runner.invoke(cli, [*args, "--json"] if as_json else args, input="y\n")

    assert result.exit_code == 2, result.output
    assert called == []
    assert "[y/N]" not in result.output
    if as_json:
        envelope = json.loads(result.stdout)
        assert envelope["status"] == "fail"
        problem = envelope["error"]
        assert problem["type"].endswith("/confirmation-required")
        assert problem["charged"] == "no"
        assert problem["next_action"] == "fix_input"
        assert "status" not in problem
        assert problem["exit_code"] == 2
    else:
        assert "--yes is required" in result.output


def test_segments_defaults_to_one_per_prompt(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`--segments` is optional: two prompts mean two segments."""
    seen: dict[str, Any] = {}

    async def _run(**kwargs: Any) -> None:
        seen.update(kwargs)

    monkeypatch.setattr("gflow_cli.cli_video._run_extend", _run)
    # Profile resolution happens after the confirm gate; stubbing it keeps this
    # test about argument shaping rather than about the machine's auth state.
    monkeypatch.setattr("gflow_cli.cli_video._resolve_profile", lambda _p: "default")
    monkeypatch.setattr("gflow_cli.cli_video._make_provider_dir", lambda _n: Path("."))

    result = runner.invoke(
        cli,
        [
            "video",
            "extend",
            MEDIA,
            "the wave recedes",
            "the gull lands",
            "--project",
            PROJECT,
            "--yes",
        ],
    )

    assert result.exit_code == 0, result.output
    assert seen["segments"] == 2
    assert seen["prompts"] == ("the wave recedes", "the gull lands")


@pytest.mark.asyncio
async def test_a_render_failure_after_billed_segments_points_at_the_free_rerender(
    _patched_client: _FakeClient, _chain_spy: dict[str, Any], tmp_path: Path
) -> None:
    """#1201 review: the segments are billed; the render is the part that failed."""
    from gflow_cli.cli_video import _extend_session
    from gflow_cli.errors import SceneConcatError

    async def _boom(_inputs: Any, *, out_path: Any) -> Any:
        raise SceneConcatError("render failed")

    _patched_client.concatenate_scene = _boom  # type: ignore[method-assign]
    with pytest.raises(SceneConcatError) as info:
        await _extend_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompts=("a",),
            segments=1,
            aspect="16:9",
            jitter_range=(0.0, 0.0),
            output_file=tmp_path / "out.mp4",
            project_id=PROJECT,
            scene_id=None,
            seed=None,
            as_json=False,
            recorder=None,
        )
    pd = info.value.to_problem_details()
    assert (pd["charged"], pd["next_action"]) == ("yes", "reconcile")
    assert f"gflow scene create --project {PROJECT}" in pd["remediation_hint"]


@pytest.mark.asyncio
async def test_an_in_flight_segment_whose_poll_failed_reads_maybe_with_its_id(
    _patched_client: _FakeClient,
    _chain_spy: dict[str, Any],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """#1201: submission leaves the in-flight segment uncertain until it finishes."""
    from gflow_cli.api.extend_chain import ExtendChainResult
    from gflow_cli.cli_video import _extend_session
    from gflow_cli.errors import TransportTimeoutError

    _chain_spy["_result"] = ExtendChainResult(
        scene_id="s",
        completed_media_ids=[],
        credits_spent=10,
        error=TransportTimeoutError(
            "poll", operation_id="seg-1", charged="maybe", next_action="reconcile"
        ),
    )
    with pytest.raises(SystemExit):
        await _extend_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompts=("a",),
            segments=1,
            aspect="16:9",
            jitter_range=(0.0, 0.0),
            output_file=None,
            project_id=PROJECT,
            scene_id=None,
            seed=None,
            as_json=True,
            recorder=None,
        )
    payload = json.loads(capsys.readouterr().out)
    assert (payload["charged"], payload["next_action"]) == ("maybe", "reconcile")
    assert payload["operation_id"] == "seg-1"


@pytest.mark.asyncio
async def test_a_failed_scene_read_before_the_render_is_reconciled_with_a_runnable_hint(
    _patched_client: _FakeClient, _chain_spy: dict[str, Any], tmp_path: Path
) -> None:
    """#1201 review: every step of the render after billed segments is covered, and
    the hint is a `gflow scene create` command that actually runs."""
    from gflow_cli.api.video_extend import ExtendStarted
    from gflow_cli.cli_video import _extend_session
    from gflow_cli.errors import NetworkError

    async def _boom(_scene_id: str, *, project_id: str) -> Any:
        raise NetworkError("scene read failed")

    _patched_client.get_scene_workflows = _boom  # type: ignore[method-assign]
    _chain_spy["_emit"] = [
        ExtendStarted(media_id="m1", workflow_id="wf-seg-1", model_key="k", unit_cost=10)
    ]
    with pytest.raises(NetworkError) as info:
        await _extend_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompts=("a",),
            segments=1,
            aspect="16:9",
            jitter_range=(0.0, 0.0),
            output_file=tmp_path / "out.mp4",
            project_id=PROJECT,
            scene_id=None,
            seed=None,
            as_json=False,
            recorder=None,
        )
    pd = info.value.to_problem_details()
    assert (pd["charged"], pd["next_action"]) == ("yes", "reconcile")
    hint = pd["remediation_hint"]
    assert f"gflow scene create --project {PROJECT}" in hint
    assert "wf-seg-1" in hint


@pytest.mark.asyncio
async def test_the_free_rerender_names_only_confirmed_segments_and_the_profile(
    _patched_client: _FakeClient, _chain_spy: dict[str, Any], tmp_path: Path
) -> None:
    """#1208 review: a segment whose poll failed is not confirmed, so the recovery
    command must not render it; and the command must reach the run's own profile."""
    from gflow_cli.api.extend_chain import ExtendChainResult
    from gflow_cli.api.video_extend import ExtendStarted
    from gflow_cli.cli_video import _extend_session
    from gflow_cli.errors import SceneConcatError

    async def _boom(_inputs: Any, *, out_path: Any) -> Any:
        raise SceneConcatError("render failed")

    _patched_client.concatenate_scene = _boom  # type: ignore[method-assign]
    _chain_spy["_emit"] = [
        ExtendStarted(media_id="m1", workflow_id="wf-seg-1", model_key="k", unit_cost=10),
        ExtendStarted(media_id="m2", workflow_id="wf-seg-2", model_key="k", unit_cost=10),
    ]
    _chain_spy["_result"] = ExtendChainResult(
        scene_id="s", completed_media_ids=["m1"], credits_spent=20
    )
    with pytest.raises(SceneConcatError) as info:
        await _extend_session(
            profile_name="other-account",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompts=("a", "b"),
            segments=2,
            aspect="16:9",
            jitter_range=(0.0, 0.0),
            output_file=tmp_path / "out.mp4",
            project_id=PROJECT,
            scene_id=None,
            seed=None,
            as_json=False,
            recorder=None,
        )
    hint = info.value.to_problem_details()["remediation_hint"]
    assert "wf-seg-1" in hint
    assert "wf-seg-2" not in hint
    assert "--profile other-account" in hint


def test_a_resumed_rerender_keeps_the_instruction_out_of_the_command() -> None:
    """#1208 review: prose inside the command made it fail in a shell."""
    from gflow_cli.cli_video import _free_rerender_hint

    hint = _free_rerender_hint("proj", "p", ["wf-1"], resumed=True)
    command, _, rest = hint.partition("--out-file <path>")
    assert command.startswith("gflow scene create --project proj --profile p wf-1")
    assert "(" not in command
    assert "earlier clips" in rest


@pytest.mark.asyncio
async def test_migrated_session_new_id_leaves_row_completed_and_drives_readers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#1299 Item 1 & 4: on flow.google.com, a Veo-key extend returning a new media id
    leaves the catalog row completed, records the local file, and drives list_videos,
    data media, and MCP ref resolvers."""
    from gflow_cli.cli_video import _extend_migrated_session
    from gflow_cli.data.queries import list_videos
    from gflow_cli.data.recorder import OperationRecorder
    from gflow_cli.data.repository import DataRepository, verified_local_path
    from gflow_cli.data.store import DataStore
    from gflow_cli.mcp.tools import _ref_meta_entry

    out_file = tmp_path / "out.mp4"
    out_file.write_bytes(b"veo-segment-bytes")
    fake = _MigratedClient(done=True, media="new-media-id")
    monkeypatch.setattr("gflow_cli.cli_video.FlowApiClient", lambda **_kw: fake)

    db_path = tmp_path / "gflow.db"
    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")
        await _extend_migrated_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompt="continue",
            aspect=None,
            output_file=out_file,
            project_id=PROJECT,
            as_json=True,
            recorder=recorder,
        )

        row_status = store.conn.execute(
            "SELECT status FROM assets WHERE flow_media_id = 'new-media-id'"
        ).fetchone()
        assert row_status is not None
        assert row_status[0] == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        asset = repo.get_asset_by_flow_media_id("p", "new-media-id")
        assert asset is not None
        assert len(asset.local_files) == 1
        assert verified_local_path(asset.local_files[0]) == out_file.resolve()

        videos = list_videos(db_path=db_path, profile="p", limit=10, offset=0)
        row = next(v for v in videos if v.media_id == "new-media-id")
        assert row.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        assert row.copy_count == 1
        assert row.local_path == str(out_file.resolve())

        entry = _ref_meta_entry(asset)
        assert entry["local_path"] == str(out_file.resolve())
        assert entry["local_sha256"]


@pytest.mark.asyncio
async def test_migrated_session_in_place_drives_write_and_read_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#1299 Item 2 & 4: an in-place extend must not leave the pre-extend download as
    verified local copy; write path invalidates stale copy and records new download;
    all readers (list_videos, MCP refs, verified_local_path) meet at the new file."""
    import hashlib

    from gflow_cli.cli_video import _extend_migrated_session
    from gflow_cli.data.models import AssetKind, AssetRecord, LocalFileRecord, ProjectRecord
    from gflow_cli.data.queries import list_videos
    from gflow_cli.data.recorder import OperationRecorder
    from gflow_cli.data.repository import DataRepository, verified_local_path
    from gflow_cli.data.store import DataStore
    from gflow_cli.mcp.tools import _ref_meta_entry, _resolve_ref_local_path

    pre_file = tmp_path / "old.mp4"
    pre_file.write_bytes(b"pre-extend-bytes")
    pre_sha = hashlib.sha256(b"pre-extend-bytes").hexdigest()

    new_file = tmp_path / "grown.mp4"
    new_file.write_bytes(b"grown-in-place-bytes")

    fake = _MigratedClient(done=True, media=MEDIA)
    monkeypatch.setattr("gflow_cli.cli_video.FlowApiClient", lambda **_kw: fake)

    db_path = tmp_path / "gflow.db"
    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        repo.upsert_profile("p", tmp_path)
        repo.upsert_project(
            ProjectRecord(
                id="pr", profile_name="p", flow_project_id=PROJECT, title="t", source="generated"
            )
        )
        repo.upsert_asset(
            AssetRecord(
                id="src",
                profile_name="p",
                flow_project_id=PROJECT,
                flow_media_id=MEDIA,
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
                metadata_json={"display_name": "source_clip"},
            )
        )
        repo.upsert_local_file(
            LocalFileRecord(
                id="lf-old",
                profile_name="p",
                asset_id="src",
                path=pre_file,
                media_type="video/mp4",
                bytes=len(b"pre-extend-bytes"),
                sha256=pre_sha,
            )
        )

        recorder = OperationRecorder(repo, prompt_mode="store")
        await _extend_migrated_session(
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            prompt="grow",
            aspect=None,
            output_file=new_file,
            project_id=PROJECT,
            as_json=True,
            recorder=recorder,
        )

        asset = repo.get_asset_by_flow_media_id("p", MEDIA)
        assert asset is not None

        # The pre-extend copy stays in the catalog, sha256 intact, but superseded, and no
        # lookup reader (data media, MCP task results, resolvers) lists it as live.
        stale = store.conn.execute(
            "SELECT sha256, superseded_at FROM local_files WHERE path = ?",
            (str(pre_file.resolve()),),
        ).fetchone()
        assert stale["sha256"] == pre_sha
        assert stale["superseded_at"] is not None
        assert pre_file.resolve() not in [f.path for f in asset.local_files]

        new_lf = next(f for f in asset.local_files if f.path == new_file.resolve())
        assert new_lf.sha256 is not None
        assert verified_local_path(new_lf) == new_file.resolve()

        # A clip is never an MCP reference image (#1540); its ref metadata still meets here.
        mcp_path, err = _resolve_ref_local_path(repo, "p", MEDIA)
        assert mcp_path is None
        assert err is not None
        assert err["error"]["title"] == "Video Clip As Reference"

        entry = _ref_meta_entry(asset)
        assert entry["local_path"] == str(new_file.resolve())

        videos = list_videos(db_path=db_path, profile="p", limit=10, offset=0)
        row = next(v for v in videos if v.media_id == MEDIA)
        assert row.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"


def test_new_id_extend_fallback_preserves_aspect_and_model(tmp_path: Path) -> None:
    """#1299 Item 3: new-id fallback when no submit row exists must record the extend's real
    outcome.aspect (e.g. 9:16) and outcome.model_key rather than defaulting to 16:9 and None."""
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_extend import ExtendOutcome
    from gflow_cli.cli_video_reporting import _record_migrated_extend
    from gflow_cli.data.recorder import OperationRecorder
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore

    out_file = tmp_path / "extended_9_16.mp4"
    out_file.write_bytes(b"extended-9-16-bytes")

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        repo.upsert_profile("p", tmp_path)
        recorder = OperationRecorder(repo, prompt_mode="store")
        outcome = ExtendOutcome(
            record=GenerationRecord(
                workflow_id="wf-916",
                project_id=PROJECT,
                media_id="media-916",
                status=1,
            ),
            video=b"extended-9-16-bytes",
            model_key="veo_cookie_extend_portrait",
            aspect="9:16",
            scene_id=None,
        )
        _record_migrated_extend(
            recorder,
            out_file,
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            project_id=PROJECT,
            outcome=outcome,
        )
        row = store.conn.execute(
            "SELECT aspect_ratio, model FROM assets WHERE flow_media_id='media-916'"
        ).fetchone()
        assert row is not None
        assert row[0] == "9:16"
        assert row[1] == "veo_cookie_extend_portrait"


def test_new_id_extend_failure_or_timeout_transitions_pending_to_terminal(tmp_path: Path) -> None:
    """#1299 Item 5: a new-id extend that fails or times out after billing (target is None)
    must move its submit-time 'pending' row to a terminal status."""
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_extend import ExtendOutcome
    from gflow_cli.api.video_extend import ExtendStarted
    from gflow_cli.cli_video_reporting import _record_migrated_extend
    from gflow_cli.data.recorder import OperationRecorder
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore

    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")
        recorder.record_started_extend(
            profile_name="p",
            profile_dir=tmp_path,
            project_id=PROJECT,
            aspect="16:9",
            started=ExtendStarted(
                media_id="failed-ext-media",
                workflow_id="wf-fail-1",
                model_key="veo_extend_lite",
                unit_cost=10,
            ),
        )
        row_pending = store.conn.execute(
            "SELECT status FROM assets WHERE flow_media_id='failed-ext-media'"
        ).fetchone()
        assert row_pending is not None
        assert row_pending[0] == "pending"

        failed_outcome = ExtendOutcome(
            record=GenerationRecord(
                workflow_id="wf-fail-1",
                project_id=PROJECT,
                media_id="failed-ext-media",
                status=4,  # failed / non-done status
            ),
            video=None,
            model_key="veo_extend_lite",
            aspect="16:9",
            scene_id=None,
        )
        _record_migrated_extend(
            recorder,
            target=None,
            profile_name="p",
            profile_dir=tmp_path,
            media_id=MEDIA,
            project_id=PROJECT,
            outcome=failed_outcome,
        )

        row_updated = store.conn.execute(
            "SELECT status FROM assets WHERE flow_media_id='failed-ext-media'"
        ).fetchone()
        assert row_updated is not None
        assert row_updated[0] != "pending"
        assert row_updated[0] == "MEDIA_GENERATION_STATUS_FAILED"


def test_cli_extend_honours_the_default_project_for_an_uncatalogued_clip(
    runner: CliRunner, _host: Any, _run_spy: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parity with every other generate command and the MCP twin: GFLOW_CLI_PROJECT."""
    monkeypatch.setenv("GFLOW_CLI_PROJECT", PROJECT)
    _host("flow.google.com")
    result = runner.invoke(cli, ["video", "extend", MEDIA, "go", "--yes"])
    assert result.exit_code == 0, result.output
    assert _run_spy["project_id"] == PROJECT


def test_cli_extend_of_an_uncatalogued_clip_without_a_project_is_exit_11(
    runner: CliRunner, _host: Any, _run_spy: dict[str, Any]
) -> None:
    _host("flow.google.com")
    result = runner.invoke(cli, ["video", "extend", MEDIA, "go", "--yes", "--json"])
    assert result.exit_code == 11
    assert _run_spy == {}


@pytest.mark.parametrize(
    ("name", "data"), [("clip.webm", b"\x1aE\xdf\xa3" + b"\x00" * 12), ("notes.txt", b"hi")]
)
def test_cli_an_unsupported_local_file_is_exit_11_before_any_project(
    runner: CliRunner,
    _host: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    name: str,
    data: bytes,
) -> None:
    created: list[str] = []

    class _Client:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_a: object) -> None:
            return None

        async def create_project(self, **_kw: Any) -> Any:
            created.append("project")

    monkeypatch.setattr("gflow_cli.cli_video.FlowApiClient", _Client)
    monkeypatch.setattr("gflow_cli.cli_video._make_provider_dir", lambda _p: tmp_path)
    monkeypatch.setattr("gflow_cli.cli_video._resolve_profile", lambda _p: "p")
    _host("flow.google.com")
    path = tmp_path / name
    path.write_bytes(data)
    result = runner.invoke(cli, ["video", "extend", str(path), "go", "--yes", "--json"])
    assert result.exit_code == 11, result.output
    error = json.loads(result.stdout)["error"]
    assert error["charged"] == "no", error
    assert "transport" not in error.get("remediation_hint", ""), error
    assert created == []


@pytest.mark.asyncio
@pytest.mark.parametrize("migrated", [True, False])
async def test_only_the_migrated_extend_launches_headless_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, migrated: bool
) -> None:
    """#1554: the flow.google.com extend is measured headless; labs.google is not."""
    from gflow_cli import config
    from gflow_cli.api.submit_policy import BrowserVisibility
    from gflow_cli.cli_video import _extend_migrated_session, _extend_session

    for name in ("GFLOW_CLI_BROWSER_VISIBILITY", "GFLOW_CLI_HEADLESS", "GFLOW_CLI_TRANSPORT"):
        monkeypatch.delenv(name, raising=False)
    config.reset_settings()
    seen: list[dict[str, Any]] = []
    fake: Any = _MigratedClient(done=True) if migrated else _FakeClient(_listing_fixture())

    def _client(**kw: Any) -> Any:
        seen.append(kw)
        return fake

    monkeypatch.setattr("gflow_cli.cli_video.FlowApiClient", _client)
    common: dict[str, Any] = {"profile_name": "p", "profile_dir": tmp_path, "media_id": MEDIA}
    with contextlib.suppress(Exception):  # only the launch is under test
        if migrated:
            await _extend_migrated_session(
                **common,
                prompt="continue",
                aspect=None,
                output_file=tmp_path / "o.mp4",
                project_id=PROJECT,
                as_json=True,
                recorder=None,
            )
        else:
            await _extend_session(
                **common,
                prompts=("continue",),
                segments=1,
                aspect="16:9",
                jitter_range=(0.0, 0.0),
                output_file=None,
                project_id=PROJECT,
                scene_id=None,
                seed=None,
                as_json=True,
                recorder=None,
            )

    assert seen, "no client was built"
    expected = BrowserVisibility.HEADLESS if migrated else None
    assert seen[0].get("visibility") is expected


def test_the_migrated_extend_json_names_its_route_and_launch() -> None:
    """#1554: like the direct shapes, the extend result says which path and browser ran."""
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_extend import ExtendOutcome
    from gflow_cli.cli_video_reporting import _migrated_extend_payload

    record = GenerationRecord(
        workflow_id="wf",
        project_id=PROJECT,
        media_id=MEDIA,
        status=3,
        video_url=None,
        poster_url=None,
        size_bytes=None,
    )
    outcome = ExtendOutcome(record=record, video=None, model_key="k", aspect="16:9", scene_id=None)
    payload = _migrated_extend_payload(
        outcome,
        "out.mp4",
        profile_name="p",
        media_id=MEDIA,
        project_id=PROJECT,
        aspect=None,
        visibility="headless",
    )
    assert (payload["route"], payload["visibility"], payload["retried"]) == (
        "ui",
        "headless",
        False,
    )
