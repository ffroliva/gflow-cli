"""The movie run service (#1459): no stdout, typed per-scene result, `submitted` resume."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import structlog

from gflow_cli.api.dto import GenerationCheckpoint
from gflow_cli.api.transports.migrated_recover import RecoveredClip
from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus
from gflow_cli.composition import (
    ManifestCard,
    Scene,
    SceneInstructions,
    StyleSpec,
    compose_prompt,
    resume_hash,
)
from gflow_cli.config import Settings
from gflow_cli.errors import (
    ContentPolicyError,
    CreditCapExceededError,
    FlowApiError,
    FlowHostMigratedError,
    UiSelectorDriftError,
)
from gflow_cli.movie_manifest import MovieManifest, MovieState, SceneState
from gflow_cli.observability import configure_logging
from gflow_cli.services import movie_run


def _manifest(*scene_ids: str) -> MovieManifest:
    return MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        scenes=tuple(Scene(id=sid, action=f"action {sid}") for sid in scene_ids),
    )


class _Client:
    """Flow client double: each submit takes the next outcome; reports acceptance first."""

    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = outcomes
        self.submits = 0
        self.caps: list[int | None] = []
        self.page = MagicMock()

    def served_route(self, *, prefer_migrated: bool = False) -> str:
        return "labs"

    async def __aenter__(self) -> _Client:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def generate_video(
        self, *, out_dir: Path, on_started: Any, on_checkpoint: Any = None, **kwargs: Any
    ) -> VideoResult:
        self.submits += 1
        self.caps.append(getattr(kwargs.get("req"), "max_credits", None))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome  # refused before Flow accepted it: nothing billed
        on_checkpoint(GenerationCheckpoint(phase="submit_attempted"))
        if isinstance(outcome, tuple):
            return self._sent(outcome, on_started, on_checkpoint)
        on_started(VideoStarted(media_id=outcome))
        path = out_dir / f"{outcome}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"clip")
        return VideoResult(
            status=VideoStatus(media_id=outcome, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=path,
            flow_operation_id=f"op-{outcome}",
        )

    @staticmethod
    def _sent(outcome: tuple[str, Any], on_started: Any, on_checkpoint: Any) -> VideoResult:
        """Sent, then: no answer (raise), a refusal Flow did not charge, an error after Flow
        accepted it, or a render Flow accepted and failed (naming a reason, or none)."""
        kind, value = outcome
        if kind == "refused":
            on_checkpoint(GenerationCheckpoint(phase="submit_refused"))
        if kind in ("unanswered", "refused"):
            raise value
        if kind == "accepted_then_raised":
            on_started(VideoStarted(media_id="m-refused"))
            raise value
        if kind == "render_refused_text":  # flow.google.com's shape: text, no reason list
            on_started(VideoStarted(media_id="m-refused"))
            return VideoResult(
                status=VideoStatus(
                    media_id="m-refused",
                    status="MEDIA_GENERATION_STATUS_FAILED",
                    error_message=f"Flow failed the generation (code 3): {value}",
                ),
                local_path=None,
            )
        if kind == "render_refused":
            on_started(VideoStarted(media_id="m-refused"))
            return VideoResult(
                status=VideoStatus(
                    media_id="m-refused",
                    status="MEDIA_GENERATION_STATUS_FAILED",
                    failure_reasons=(value,),
                ),
                local_path=None,
            )
        on_started(VideoStarted(media_id=value))
        return VideoResult(
            status=VideoStatus(media_id=value, status="MEDIA_GENERATION_STATUS_FAILED"),
            local_path=None,
            quoted_credits=5,
        )


async def _run(
    tmp_path: Path,
    manifest: MovieManifest,
    state: MovieState,
    client: _Client,
    *,
    progress: Any = None,
    max_credits: int | None = None,
    continue_on_error: bool = True,
) -> movie_run.MovieRunResult:
    async def recover(page: object, **kw: Any) -> RecoveredClip:
        path = Path(kw["out_dir"]) / f"{kw['media_id']}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"clip")
        return RecoveredClip(media_id=kw["media_id"], workflow_id="wf", path=path, bytes=4)

    with (
        patch.object(movie_run, "OperationRecorder") as recorder,
        patch.object(movie_run, "FlowApiClient", return_value=client),
        patch.object(movie_run, "video_client_visibility", new=AsyncMock()),
        patch.object(movie_run, "recover_clip", new=AsyncMock(side_effect=recover)),
        patch("asyncio.sleep", new=AsyncMock()),
    ):
        recorder.open.return_value = MagicMock()
        return await movie_run.run_movie(
            manifest=manifest,
            state=state,
            state_path=tmp_path / "m-state.json",
            profile_name="p",
            profile_dir=tmp_path / "profile",
            out_dir=tmp_path / "out",
            continue_on_error=continue_on_error,
            progress=progress,
            max_credits=max_credits,
        )


async def test_service_never_writes_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Scenario 19 at unit level: without a progress callback nothing reaches stdout once
    logging is set up as the MCP server sets it up (structlog on stderr)."""
    configure_logging()
    try:
        await _run(tmp_path, _manifest("s1"), MovieState(title="T", project="p"), _Client(["m1"]))
    finally:
        structlog.reset_defaults()

    assert capsys.readouterr().out == ""


async def test_progress_lines_go_to_the_callback(tmp_path: Path) -> None:
    lines: list[str] = []
    await _run(
        tmp_path,
        _manifest("s1"),
        MovieState(title="T", project="p"),
        _Client(["m1"]),
        progress=lines.append,
    )

    assert any("Generating scene" in line for line in lines)
    assert any("Movie run complete" in line for line in lines)


async def test_result_reports_each_scene(tmp_path: Path) -> None:
    drift = UiSelectorDriftError(detail="drift", charged="no")
    result = await _run(
        tmp_path, _manifest("s1", "s2"), MovieState(title="T", project="p"), _Client(["m1", drift])
    )

    assert result.status == "partial"
    by_id = {s.id: s for s in result.scenes}
    assert (by_id["s1"].status, by_id["s1"].downloaded, by_id["s1"].media_id) == ("ok", True, "m1")
    assert by_id["s2"].status == "failed"
    assert result.handoff_path.name == "m-handoff.json"


async def test_accepted_scene_is_saved_submitted_before_it_finishes(tmp_path: Path) -> None:
    """Scenario 18: once Flow accepts a scene, the state file says so, so a crash cannot
    lead a resumed run to bill it again."""
    seen: dict[str, str] = {}
    state = MovieState(title="T", project="p")
    original_save = MovieState.save

    def spy(self: MovieState, path: Path) -> None:
        if "s1" in self.scenes:
            seen.setdefault("first_status", self.scenes["s1"].status)
        original_save(self, path)

    with patch.object(MovieState, "save", spy):
        await _run(tmp_path, _manifest("s1"), state, _Client(["m1"]))

    assert seen["first_status"] == "submitting"  # then "submitted" once Flow accepts it
    assert state.scenes["s1"].status == "completed"


async def test_submitted_scene_is_fetched_on_resume_never_resubmitted(tmp_path: Path) -> None:
    """Scenarios 1 and 18: a scene left `submitted` by a stopped run is fetched by media id."""
    state = MovieState(title="T", project="p")
    state.scenes["s1"] = SceneState(
        media_id="m-left", flow_operation_id=None, local_path=None, status="submitted"
    )
    client = _Client([])

    result = await _run(tmp_path, _manifest("s1"), state, client)

    assert client.submits == 0
    assert result.status == "ok"
    assert result.scenes[0].media_id == "m-left"
    assert state.scenes["s1"].local_path is not None
    assert state.scenes["s1"].status == "completed"  # a later prompt change regenerates it


async def test_a_cancel_at_the_submit_gate_stops_the_run_even_continuing_on_error(
    tmp_path: Path,
) -> None:
    """Scenario 16: `tasks/cancel` stops scene k at its submit gate; the scenes after it never
    start, though the run continues on ordinary scene errors."""
    from gflow_cli.errors import TaskCancelledError

    client = _Client(["m1", TaskCancelledError(detail="cancelled"), "m3"])
    state = MovieState(title="T", project="p")

    with pytest.raises(TaskCancelledError):
        await _run(tmp_path, _manifest("s1", "s2", "s3"), state, client)

    assert client.submits == 2
    assert "s3" not in state.scenes
    assert state.scenes["s1"].status == "completed"


async def test_a_failed_fetch_after_a_stop_keeps_the_stopping_error(tmp_path: Path) -> None:
    """A cap stop must surface as the cap error (exit 45), even when the follow-up fetch of
    an earlier billed scene fails with something untyped."""
    from gflow_cli.errors import CreditCapExceededError

    state = MovieState(title="T", project="p")
    state.scenes["s1"] = SceneState(
        media_id="m1", flow_operation_id=None, local_path=None, status="completed"
    )
    client = _Client([CreditCapExceededError(quoted=8, max_credits=2)])
    manifest = _manifest("s1", "s2")
    state.scenes["s1"] = SceneState(
        media_id="m1",
        flow_operation_id=None,
        local_path=None,
        status="completed",
        prompt=compose_prompt(manifest.style, manifest.scenes[0], {}),
    )

    with (
        patch.object(movie_run, "recover_clip", new=AsyncMock(side_effect=RuntimeError("bug"))),
        pytest.raises(CreditCapExceededError),
    ):
        await _run_without_fetch_patch(tmp_path, manifest, state, client)


async def _run_without_fetch_patch(
    tmp_path: Path,
    manifest: MovieManifest,
    state: MovieState,
    client: _Client,
    *,
    settings: Settings | None = None,
) -> movie_run.MovieRunResult:
    with (
        patch.object(movie_run, "OperationRecorder") as recorder,
        patch.object(movie_run, "FlowApiClient", return_value=client),
        patch.object(movie_run, "video_client_visibility", new=AsyncMock()),
        patch("asyncio.sleep", new=AsyncMock()),
    ):
        recorder.open.return_value = MagicMock()
        return await movie_run.run_movie(
            manifest=manifest,
            state=state,
            state_path=tmp_path / "m-state.json",
            profile_name="p",
            profile_dir=tmp_path / "profile",
            out_dir=tmp_path / "out",
            continue_on_error=True,
            settings=settings,
        )


async def test_a_scene_is_saved_submitting_once_it_passes_the_gate(tmp_path: Path) -> None:
    """Between the submit and Flow's answer a crash leaves no media id; the state file still
    says the scene was sent."""
    seen: list[str] = []
    original_save = MovieState.save

    def spy(self: MovieState, path: Path) -> None:
        if "s1" in self.scenes:
            seen.append(self.scenes["s1"].status)
        original_save(self, path)

    with patch.object(MovieState, "save", spy):
        await _run(tmp_path, _manifest("s1"), MovieState(title="T", project="p"), _Client(["m1"]))

    assert seen[:3] == ["submitting", "submitted", "completed"]


async def test_a_submitting_scene_is_never_sent_again_on_resume(tmp_path: Path) -> None:
    state = MovieState(title="T", project="p")
    state.scenes["s1"] = SceneState(
        media_id="", flow_operation_id=None, local_path=None, status="submitting"
    )
    client = _Client(["m2"])

    result = await _run(tmp_path, _manifest("s1", "s2"), state, client, progress=None)

    assert client.submits == 1  # only s2
    assert {s.id: s.status for s in result.scenes}["s1"] == "unconfirmed"
    assert result.partial


async def test_an_unbilled_refusal_restores_the_scene_record(tmp_path: Path) -> None:
    from gflow_cli.api.credit_cap import CreditBudget
    from gflow_cli.services.movie_run import MovieRunContext, _BriefSyncCache, _scene_observer

    state = MovieState(title="T", project="p")
    before = SceneState(media_id="m0", flow_operation_id=None, local_path="x", status="completed")
    state.scenes["s1"] = before
    context = MovieRunContext(
        _manifest("s1"),
        state,
        tmp_path / "s.json",
        "p",
        tmp_path,
        tmp_path,
        _BriefSyncCache(),
        CreditBudget(None),
    )
    observe = _scene_observer(context, Scene(id="s1", action="a"), "prompt")

    observe(GenerationCheckpoint(phase="submit_attempted"))
    assert state.scenes["s1"].status == "submitting"
    observe(GenerationCheckpoint(phase="submit_refused"))

    assert state.scenes["s1"] == before


async def test_a_changed_prompt_is_listed_as_regenerated(tmp_path: Path) -> None:
    """Scenario 3: a scene re-billed because its prompt changed is named in the result."""
    manifest = _manifest("s1")
    clip = tmp_path / "old.mp4"
    clip.write_bytes(b"clip")
    state = MovieState(title="T", project="p")
    state.scenes["s1"] = SceneState(
        media_id="m-old",
        flow_operation_id=None,
        local_path=str(clip),
        status="completed",
        prompt="an older prompt",
    )
    assert compose_prompt(manifest.style, manifest.scenes[0], {}) != "an older prompt"

    result = await _run(tmp_path, manifest, state, _Client(["m-new"]))

    assert result.regenerated == ("s1",)
    assert result.scenes[0].media_id == "m-new"


async def test_a_submit_flow_never_answered_is_not_sent_again(tmp_path: Path) -> None:
    """Sent, then a timeout with no media id: Flow may have taken and billed it, so the scene
    stays `submitting` and the next run sends nothing."""
    state = MovieState(title="T", project="p")
    with pytest.raises(TimeoutError):  # a run that delivered nothing raises its error
        await _run(
            tmp_path, _manifest("s1"), state, _Client([("unanswered", TimeoutError("late"))])
        )
    assert state.scenes["s1"].status == "submitting"

    again = _Client(["m-twice"])
    await _run(tmp_path, _manifest("s1"), state, again)

    assert again.submits == 0


async def test_a_submit_flow_provably_did_not_take_stays_retryable(tmp_path: Path) -> None:
    """An error that proves nothing was charged leaves the scene to be generated again."""
    state = MovieState(title="T", project="p")
    refusal = UiSelectorDriftError(detail="drift", charged="no")
    with pytest.raises(UiSelectorDriftError):
        await _run(tmp_path, _manifest("s1"), state, _Client([("unanswered", refusal)]))
    assert state.scenes["s1"].status == "failed"

    again = _Client(["m1"])
    await _run(tmp_path, _manifest("s1"), state, again)

    assert again.submits == 1


async def test_a_refused_regeneration_keeps_the_delivered_clip_record(tmp_path: Path) -> None:
    """A changed prompt is refused without charge: the old clip's record survives, so
    reverting the prompt finds it."""
    state = MovieState(title="T", project="p")
    old = tmp_path / "old.mp4"
    old.write_bytes(b"clip")
    before = SceneState(
        media_id="m0",
        flow_operation_id=None,
        local_path=str(old),
        status="completed",
        prompt="an older prompt",
    )
    state.scenes["s1"] = before
    refusal = UiSelectorDriftError(detail="waf", charged="no")

    await _run(tmp_path, _manifest("s1"), state, _Client([("refused", refusal)]))

    assert state.scenes["s1"] == before


async def test_a_render_flow_failed_counts_against_the_cap(tmp_path: Path) -> None:
    """Flow took scene 1 and failed it: its quote is spent from the run's cap before
    scene 2 is sent."""
    client = _Client([("render_failed", "m1"), "m2"])

    with pytest.raises(CreditCapExceededError):  # the double charges s2 regardless of its cap
        await _run(
            tmp_path,
            _manifest("s1", "s2"),
            MovieState(title="T", project="p"),
            client,
            max_credits=5,
        )

    assert client.caps == [5, 0]


@pytest.mark.parametrize("route", ["migrated", "blocked"])
async def test_movie_run_refuses_later_scene_cards_on_migrated_host_before_scene_1(
    tmp_path: Path, route: str
) -> None:
    """#1812: instruction cards on a later scene stop the run BEFORE scene 1 is submitted."""
    manifest = MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        scenes=(
            Scene(id="s1", action="plain intro"),
            Scene(
                id="s2",
                action="styled shot",
                instructions=SceneInstructions(
                    card=(ManifestCard(title="Look", text="Warm grade."),)
                ),
            ),
        ),
    )
    client = _Client(["m1", "m2"])
    client.served_route = lambda *, prefer_migrated=False: route  # type: ignore[attr-defined]

    with pytest.raises(FlowHostMigratedError) as exc:
        await _run_without_fetch_patch(
            tmp_path, manifest, MovieState(title="T", project="p"), client
        )

    assert client.submits == 0
    assert exc.value.charged == "no"
    assert exc.value.resolved_next_action() == "none"


async def test_movie_run_refuses_global_instruction_cards_before_scene_1(tmp_path: Path) -> None:
    """#1812: top-level [[instructions.card]] also refuses before any character or scene."""
    manifest = MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        instructions=(ManifestCard(title="Global", text="Noir."),),
        scenes=(Scene(id="s1", action="plain intro"),),
    )
    client = _Client(["m1"])
    client.served_route = lambda *, prefer_migrated=False: "migrated"  # type: ignore[attr-defined]

    with pytest.raises(FlowHostMigratedError):
        await _run_without_fetch_patch(
            tmp_path, manifest, MovieState(title="T", project="p"), client
        )

    assert client.submits == 0


async def test_movie_run_skips_completed_card_scene_on_migrated_host(tmp_path: Path) -> None:
    """#1812: resuming when the card-bearing scene is already completed on disk still runs."""
    clip1 = tmp_path / "out" / "m1.mp4"
    clip1.parent.mkdir(parents=True)
    clip1.write_bytes(b"clip")
    manifest = MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        scenes=(
            Scene(
                id="s1",
                action="done styled shot",
                instructions=SceneInstructions(card=(ManifestCard(title="L", text="Warm."),)),
            ),
            Scene(id="s2", action="plain finale"),
        ),
    )
    state = MovieState(title="T", project="p")
    prompt1 = compose_prompt(manifest.style, manifest.scenes[0], manifest.characters)
    state.scenes["s1"] = SceneState(
        media_id="m1",
        flow_operation_id="op-1",
        local_path=str(clip1),
        status="completed",
        prompt=prompt1,
        style_hash=resume_hash(prompt1),
    )
    client = _Client(["m2"])
    client.served_route = lambda *, prefer_migrated=False: "migrated"  # type: ignore[attr-defined]

    res = await _run_without_fetch_patch(tmp_path, manifest, state, client)
    assert res.status == "ok"
    assert client.submits == 1


async def test_movie_run_recovers_submitted_billed_clip_when_instructions_refuse(
    tmp_path: Path,
) -> None:
    """#1812: preflight instruction refusal still fetches already-billed clips missing on disk."""
    manifest = MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        scenes=(
            Scene(id="s1", action="already submitted"),
            Scene(
                id="s2",
                action="styled shot",
                instructions=SceneInstructions(card=(ManifestCard(title="L", text="Warm."),)),
            ),
        ),
    )
    state = MovieState(title="T", project="p")
    state.scenes["s1"] = SceneState(
        media_id="m-submitted",
        flow_operation_id=None,
        local_path=None,
        status="submitted",
        prompt=compose_prompt(manifest.style, manifest.scenes[0], manifest.characters),
    )
    client = _Client(["m-new"])
    client.served_route = lambda *, prefer_migrated=False: "migrated"  # type: ignore[attr-defined]
    recovered_path = tmp_path / "out" / "m-submitted.mp4"
    recovered_path.parent.mkdir(parents=True)
    recovered_path.write_bytes(b"clip")

    with (
        patch.object(
            movie_run,
            "recover_clip",
            new=AsyncMock(
                return_value=RecoveredClip(
                    media_id="m-submitted", workflow_id="wf-1", path=recovered_path, bytes=4
                )
            ),
        ) as mock_recover,
        pytest.raises(FlowHostMigratedError) as exc,
    ):
        await _run_without_fetch_patch(tmp_path, manifest, state, client)

    mock_recover.assert_awaited_once()
    assert client.submits == 0
    assert state.scenes["s1"].local_path == str(recovered_path)
    assert exc.value.charged == "no"
    assert exc.value.resolved_next_action() == "none"


async def test_movie_run_refuses_host_switching_plan_on_auto_before_scene_1(
    tmp_path: Path,
) -> None:
    """#1812: an initial labs page with an earlier plain T2V scene (prefer_migrated=True ->
    migrated) refuses BEFORE Scene 1 submits and switches the client to flow.google.com."""
    manifest = MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        scenes=(
            Scene(id="s1", action="plain intro"),
            Scene(
                id="s2",
                action="styled shot",
                instructions=SceneInstructions(card=(ManifestCard(title="L", text="Warm."),)),
            ),
        ),
    )
    client_auto = _Client(["m1", "m2"])
    client_auto.served_route = (  # type: ignore[attr-defined]
        lambda *, prefer_migrated=False: "migrated" if prefer_migrated else "labs"
    )

    with pytest.raises(FlowHostMigratedError) as exc:
        await _run_without_fetch_patch(
            tmp_path, manifest, MovieState(title="T", project="p"), client_auto
        )

    assert client_auto.submits == 0
    assert exc.value.charged == "no"
    assert exc.value.resolved_next_action() == "none"

    # When pinned to labs.google on a labs page, prefer_migrated=True stays "labs" and proceeds.
    from gflow_cli.api.image import ProjectBrief

    client_labs = _Client(["m1", "m2"])
    client_labs.served_route = lambda *, prefer_migrated=False: "labs"  # type: ignore[attr-defined]
    client_labs.get_agent_info = AsyncMock(  # type: ignore[attr-defined]
        return_value=ProjectBrief(enabled=True, cards=())
    )
    client_labs.patch_agent_info = AsyncMock(return_value={})  # type: ignore[attr-defined]
    res = await _run_without_fetch_patch(
        tmp_path, manifest, MovieState(title="T", project="p"), client_labs
    )
    assert res.status == "ok"
    assert client_labs.submits == 2


def _labs_client(outcomes: list[Any]) -> _Client:
    """A client on a labs.google page whose ``auto`` text-to-video goes to flow.google.com."""
    from gflow_cli.api.image import ProjectBrief

    client = _Client(outcomes)
    client.served_route = (  # type: ignore[attr-defined]
        lambda *, prefer_migrated=False: "migrated" if prefer_migrated else "labs"
    )
    client.get_agent_info = AsyncMock(  # type: ignore[attr-defined]
        return_value=ProjectBrief(enabled=True, cards=())
    )
    client.patch_agent_info = AsyncMock(return_value={})  # type: ignore[attr-defined]
    return client


_GLOBAL = (ManifestCard(title="Global", text="Noir."),)


async def test_a_one_scene_labs_movie_with_global_cards_runs_under_auto(tmp_path: Path) -> None:
    """#1812: the card scene syncs before its own submit, so it is not an earlier scene."""
    manifest = MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        instructions=_GLOBAL,
        scenes=(Scene(id="s1", action="plain intro"),),
    )
    client = _labs_client(["m1"])

    res = await _run_without_fetch_patch(
        tmp_path, manifest, MovieState(title="T", project="p"), client
    )

    assert res.status == "ok"
    assert client.submits == 1


async def test_a_brief_synced_once_is_not_synced_after_the_switch(tmp_path: Path) -> None:
    """#1812: scene 2 shares scene 1's cards, so _BriefSyncCache skips its sync: no refusal."""
    manifest = MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        instructions=_GLOBAL,
        scenes=(Scene(id="s1", action="intro"), Scene(id="s2", action="finale")),
    )
    client = _labs_client(["m1", "m2"])

    res = await _run_without_fetch_patch(
        tmp_path, manifest, MovieState(title="T", project="p"), client
    )

    assert res.status == "ok"
    assert client.submits == 2
    client.get_agent_info.assert_awaited_once()  # type: ignore[attr-defined]


async def test_an_invalid_scene_fails_on_its_own_instead_of_aborting_the_run(
    tmp_path: Path,
) -> None:
    """#1812: a scene whose request is invalid keeps its per-scene failure under
    --continue-on-error; the pre-run scan does not raise its ValueError for the whole run."""
    card = SceneInstructions(card=(ManifestCard(title="L", text="Warm."),))
    manifest = MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        scenes=(
            Scene(id="s1", action="bad model", model="bogus"),
            Scene(id="s2", action="styled", instructions=card),
        ),
    )
    client = _labs_client(["m2"])

    res = await _run_without_fetch_patch(
        tmp_path, manifest, MovieState(title="T", project="p"), client
    )

    assert client.submits == 1
    assert res.status != "ok"


async def test_flow_host_labs_google_skips_the_switch_scan(tmp_path: Path) -> None:
    """#1812: pinned to labs.google, no scene switches the run, so the scan never refuses."""
    card = SceneInstructions(card=(ManifestCard(title="L", text="Warm."),))
    manifest = MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        scenes=(Scene(id="s1", action="intro"), Scene(id="s2", action="styled", instructions=card)),
    )
    client = _labs_client(["m1", "m2"])

    res = await _run_without_fetch_patch(
        tmp_path,
        manifest,
        MovieState(title="T", project="p"),
        client,
        settings=Settings(home=tmp_path, flow_host="labs.google"),
    )

    assert res.status == "ok"
    assert client.submits == 2


async def test_a_failed_refetch_still_reports_the_instructions_refusal(tmp_path: Path) -> None:
    """#1812: a billed clip that cannot be fetched is logged; the exit-36 refusal is raised."""
    card = SceneInstructions(card=(ManifestCard(title="L", text="Warm."),))
    manifest = MovieManifest(
        title="T",
        project="p",
        style=StyleSpec(),
        characters={},
        scenes=(Scene(id="s1", action="submitted"), Scene(id="s2", action="x", instructions=card)),
    )
    state = MovieState(title="T", project="p")
    state.scenes["s1"] = SceneState(
        media_id="m-submitted",
        flow_operation_id=None,
        local_path=None,
        status="submitted",
        prompt=compose_prompt(manifest.style, manifest.scenes[0], manifest.characters),
    )
    client = _Client([])
    client.served_route = lambda *, prefer_migrated=False: "migrated"  # type: ignore[method-assign]

    with (
        structlog.testing.capture_logs() as logs,
        # A fetch that raises past its own per-clip handler (a state-file write, say).
        patch.object(movie_run, "_fetch_billed_clip", new=AsyncMock(side_effect=OSError("x"))),
        pytest.raises(FlowHostMigratedError),
    ):
        await _run_without_fetch_patch(tmp_path, manifest, state, client)

    assert client.submits == 0
    assert any(e["event"] == "movie.refetch_after_stop_failed" for e in logs)


async def test_create_character_prints_each_result_warning(tmp_path: Path) -> None:
    """#1811: a slot whose media id was not read is said, not dropped."""
    from gflow_cli.api.character import CharacterCreateResult

    unread = {
        "type": "character_media_unread",
        "slot": "body",
        "workflow_id": "wf1",
        "message": "the body image was generated but gflow could not read its media id.",
    }
    result = CharacterCreateResult(
        entity_id="ent",
        project_id="p",
        workflow_ids=("wf0", "wf1"),
        primary_media_ids=("m0", ""),
        name="Nora",
        voice=None,
        image_paths=("face.png", None),
        warnings=(unread,),
    )
    said: list[str] = []
    token = movie_run._PROGRESS.set(said.append)  # noqa: SLF001
    try:
        with patch.object(movie_run, "character_create", AsyncMock(return_value=result)):
            await movie_run._create_character(  # noqa: SLF001
                client=MagicMock(),
                recorder=MagicMock(),
                char=MagicMock(face_prompt="f", body_prompt="b", model="m", voice=None),
                project_id="p",
                profile_name="x",
                profile_dir=tmp_path,
                state=MagicMock(characters={}),
                state_path=tmp_path / "state.json",
            )
    finally:
        movie_run._PROGRESS.reset(token)  # noqa: SLF001
    assert any(unread["message"] in line for line in said), said


@pytest.mark.parametrize(
    "scene2_err",
    [
        pytest.param("typed_maybe", id="typed_maybe"),
        pytest.param("untyped_unmarked", id="untyped_unmarked"),
    ],
)
async def test_continue_on_error_presubmit_untyped_then_unresolved_submit_clears_uncharged_1968(
    tmp_path: Path, scene2_err: str
) -> None:
    """#1968 review: scene 1 pre-submit untyped + scene 2 unresolved submit -> charged='maybe'."""
    from gflow_cli.errors import (
        TransportTimeoutError,
        is_marked_uncharged,
        nothing_submitted,
    )

    try:
        with nothing_submitted():
            raise RuntimeError("scene 1 pre-submit boom")
    except RuntimeError as exc:
        scene1_exc = exc
    assert is_marked_uncharged(scene1_exc) is True

    second: Exception = (
        TransportTimeoutError("scene 2 unanswered", charged="maybe")
        if scene2_err == "typed_maybe"
        else RuntimeError("scene 2 post-submit crash")
    )
    client = _Client([scene1_exc, ("unanswered", second)])

    with pytest.raises(RuntimeError) as info:
        await _run(tmp_path, _manifest("s1", "s2"), MovieState(title="T", project="p"), client)

    assert info.value is scene1_exc
    assert is_marked_uncharged(info.value) is False


@pytest.mark.parametrize(
    ("scene1_kind", "expected_action", "expected_retryable"),
    [
        ("retryable_no", "reconcile", False),
        ("non_retryable_no", "none", False),
    ],
)
async def test_continue_on_error_presubmit_typed_then_unresolved_submit_becomes_maybe_1968(
    tmp_path: Path,
    scene1_kind: str,
    expected_action: str,
    expected_retryable: bool,
) -> None:
    """#1968 review: scene 1 typed charged='no' + scene 2 unresolved submit -> charged='maybe'."""
    from gflow_cli.errors import FlowAppError, GFlowError, is_retryable

    scene1_exc: GFlowError = (
        FlowAppError("scene 1 pre-submit blip", charged="no")
        if scene1_kind == "retryable_no"
        else UiSelectorDriftError("scene 1 missing button", charged="no")
    )
    client = _Client([scene1_exc, ("unanswered", RuntimeError("scene 2 unanswered"))])

    with pytest.raises(GFlowError) as info:
        await _run(tmp_path, _manifest("s1", "s2"), MovieState(title="T", project="p"), client)

    assert info.value is scene1_exc
    assert info.value.charged == "maybe"
    assert info.value.resolved_next_action() == expected_action
    assert is_retryable(info.value) is expected_retryable


async def test_continue_on_error_all_presubmit_uncharged_keeps_charged_no_1968(
    tmp_path: Path,
) -> None:
    """#1968 review: when every failed scene is proven uncharged, charged='no' stays intact."""
    from gflow_cli.errors import FlowAppError, is_marked_uncharged, is_retryable, nothing_submitted

    try:
        with nothing_submitted():
            raise RuntimeError("scene 1 pre-submit boom")
    except RuntimeError as exc:
        untyped_1 = exc
    try:
        with nothing_submitted():
            raise RuntimeError("scene 2 pre-submit boom")
    except RuntimeError as exc:
        untyped_2 = exc

    client_untyped = _Client([untyped_1, UiSelectorDriftError("scene 2 pre-submit", charged="no")])
    with pytest.raises(RuntimeError) as info_untyped:
        await _run(
            tmp_path / "case_a",
            _manifest("s1", "s2"),
            MovieState(title="T", project="p"),
            client_untyped,
        )
    assert info_untyped.value is untyped_1
    assert is_marked_uncharged(info_untyped.value) is True

    typed_1 = FlowAppError("scene 1 pre-submit blip", charged="no")
    client_typed = _Client([typed_1, untyped_2])
    with pytest.raises(FlowAppError) as info_typed:
        await _run(
            tmp_path / "case_b",
            _manifest("s1", "s2"),
            MovieState(title="T", project="p"),
            client_typed,
        )
    assert info_typed.value is typed_1
    assert info_typed.value.charged == "no"
    assert info_typed.value.resolved_next_action() == "retry"
    assert is_retryable(info_typed.value) is True


@pytest.mark.parametrize("stopping", ["cap", "cancel"])
async def test_a_run_stopping_error_after_an_unresolved_submit_is_not_uncharged_1968(
    tmp_path: Path, stopping: str
) -> None:
    """The reverse order: scene 1 may have billed, then scene 2 stops the whole run."""
    from gflow_cli.errors import CreditCapExceededError, TaskCancelledError

    error = (
        CreditCapExceededError(quoted=50, max_credits=10)
        if stopping == "cap"
        else TaskCancelledError("cancelled", charged="no")
    )
    client = _Client([("unanswered", RuntimeError("scene 1 unanswered")), error])

    with pytest.raises(type(error)) as info:
        await _run(tmp_path, _manifest("s1", "s2"), MovieState(title="T", project="p"), client)

    assert info.value.charged == "maybe"
    assert "nothing was charged" not in (info.value.remediation_hint or "")


async def test_a_billed_scene_then_an_untyped_presubmit_error_is_not_uncharged_1968(
    tmp_path: Path,
) -> None:
    """Fail-fast: scene 1 delivered and billed, so scene 2's mark must not survive."""
    from gflow_cli.errors import is_marked_uncharged, nothing_submitted

    try:
        with nothing_submitted():
            raise RuntimeError("scene 2 pre-submit boom")
    except RuntimeError as exc:
        second = exc
    client = _Client(["ok", second])

    with pytest.raises(RuntimeError) as info:
        await _run(
            tmp_path,
            _manifest("s1", "s2"),
            MovieState(title="T", project="p"),
            client,
            continue_on_error=False,
        )

    assert info.value is second
    assert is_marked_uncharged(info.value) is False


async def test_an_untyped_presubmit_error_after_the_checkpoint_frees_the_scene_1968(
    tmp_path: Path,
) -> None:
    """A proven-unsent scene must not stay ``submitting``: a resume would never send it."""
    from gflow_cli.errors import nothing_submitted

    try:
        with nothing_submitted():
            raise RuntimeError("the gate timed out")
    except RuntimeError as exc:
        unsent = exc
    state = MovieState(title="T", project="p")

    with pytest.raises(RuntimeError, match="the gate timed out"):
        await _run(tmp_path, _manifest("s1"), state, _Client([("unanswered", unsent)]))

    assert state.scenes["s1"].status == "failed"


_IP_FILTER = "PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER"
_UNSAFE = "PUBLIC_ERROR_UNSAFE_GENERATION"


def _refusal(source: str, reason: str) -> Exception:
    """The error gflow's own classifiers build for a refusal naming *reason*."""
    from gflow_cli.api.submit_policy import classify_reply
    from gflow_cli.api.transports._common import generation_error
    from gflow_cli.api.transports._mc_refusal import _submit_refusal

    if source == "http_400":
        body = {"error": {"code": 400, "details": [{"reason": reason}]}}
        return generation_error(status=400, route="video:generate", body=body)
    frames = [["wrb.fr", "Z9cAtf", None, None, None, [7, None, [["t", [reason]]]]]]
    reply = ")]}'\n\n1234\n" + json.dumps(frames)
    if source == "composer":
        refusal = _submit_refusal(reply, ("Z9cAtf",))
        assert refusal is not None
        return refusal
    with pytest.raises(ContentPolicyError) as caught:
        classify_reply("Z9cAtf", 200, reply)
    return caught.value


def _refused_scene(route: str, reason: str) -> tuple[str, Any]:
    """One scene outcome per route a refusal takes to the movie run."""
    if route.startswith("render_refused"):
        return route, reason  # returned as a failed status, not raised
    if route == "accepted_then_raised":
        return route, ContentPolicyError(f"video generation failed: {reason}")
    return "unanswered", _refusal(route, reason)


_REFUSAL_ROUTES = [
    "http_400",
    "composer",
    "direct",
    "accepted_then_raised",
    "render_refused",
    "render_refused_text",
]


@pytest.mark.parametrize("fail_fast", [False, True])
@pytest.mark.parametrize("route", _REFUSAL_ROUTES)
async def test_a_refusal_of_unmeasured_billing_is_not_sent_again_on_resume_2232(
    tmp_path: Path, route: str, fail_fast: bool
) -> None:
    """Whether Flow bills an IP-filtered attempt is not measured, so a resume, even with a
    corrected prompt, must not send the scene a second time."""
    manifest = _manifest("s1")
    state = MovieState(title="T", project="p")
    with pytest.raises(FlowApiError) as refused:
        await _run(
            tmp_path,
            manifest,
            state,
            _Client([_refused_scene(route, _IP_FILTER)]),
            continue_on_error=not fail_fast,
        )

    lines: list[str] = []
    saved = MovieState.load(tmp_path / "m-state.json", title="T", project="p")
    corrected = replace(manifest, scenes=(Scene(id="s1", action="another subject"),))
    again = _Client(["m-twice"])
    result = await _run(tmp_path, corrected, saved, again, progress=lines.append)

    assert again.submits == 0
    assert result.scenes[0].status == "unconfirmed"
    assert any("not sent again" in line and "new id" in line for line in lines)
    assert "new id" in refused.value.remediation  # the failed run already says so
    # A new prompt under the same id would not be sent, so `fix_input` would mislead a caller.
    assert refused.value.resolved_next_action() == "reconcile"
    named = "m-refused" if route.startswith(("accepted", "render")) else None
    assert result.scenes[0].media_id == named
    if route.startswith("render"):  # a clip Flow refused is not a proven charge
        assert refused.value.charged == "maybe"


@pytest.mark.parametrize("route", _REFUSAL_ROUTES)
async def test_an_ordinary_safety_refusal_is_sent_again_on_resume(
    tmp_path: Path, route: str
) -> None:
    """The existing rule: the scene is `failed`, so a corrected prompt is generated."""
    state = MovieState(title="T", project="p")
    with pytest.raises(FlowApiError) as refused:
        await _run(tmp_path, _manifest("s1"), state, _Client([_refused_scene(route, _UNSAFE)]))
    assert state.scenes["s1"].status == "failed"
    assert "new id" not in refused.value.remediation

    again = _Client(["m1"])
    await _run(tmp_path, _manifest("s1"), state, again)

    assert again.submits == 1


async def test_an_ip_refusal_that_proves_no_charge_is_sent_again_after_a_billed_scene(
    tmp_path: Path,
) -> None:
    """The scene's own `charged` decides, not the run-wide one an earlier clip turns to yes."""
    refusal = ContentPolicyError(f"Flow refused the upload: {_IP_FILTER}", charged="no")
    state = MovieState(title="T", project="p")

    await _run(tmp_path, _manifest("s1", "s2"), state, _Client(["m1", ("unanswered", refusal)]))

    assert refusal.charged == "yes"  # the run billed s1
    assert state.scenes["s2"].status == "failed"
    again = _Client(["m2"])
    await _run(tmp_path, _manifest("s1", "s2"), state, again)
    assert again.submits == 1
