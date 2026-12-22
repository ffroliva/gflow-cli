"""Tests for `gflow movie` — movie.toml orchestrator CLI."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli import config
from gflow_cli.cli import main as cli_main
from gflow_cli.composition import Character, ManifestCard, Scene, SceneInstructions, StyleSpec
from gflow_cli.errors import (
    ContentPolicyError,
    CreditCapExceededError,
    FlowApiError,
    UiSelectorDriftError,
)
from gflow_cli.movie_manifest import (
    CharacterState,
    MovieManifest,
    MovieState,
    SceneState,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fast_movie_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """Avoid real 5 s inter-scene sleeps and Rich show_locals traceback rendering in unit tests."""
    import structlog

    from gflow_cli.services import movie_run

    monkeypatch.setattr(movie_run, "_SCENE_COOLDOWN_S", 0.0)
    cfg = structlog.get_config()
    processors = [
        structlog.dev.ConsoleRenderer(
            colors=False, exception_formatter=structlog.dev.plain_traceback
        )
        if isinstance(p, structlog.dev.ConsoleRenderer)
        else p
        for p in cfg["processors"]
    ]
    structlog.configure(**(cfg | {"processors": processors}))


def _write_toml(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


def _make_video_result(*, succeeded: bool = True, flow_op_id: str | None = "op-1") -> MagicMock:
    r = MagicMock()
    r.status.media_id = "media-1"
    r.status.succeeded = succeeded
    r.status.failure_reasons = []
    r.status.error_message = "video failed"
    r.flow_operation_id = flow_op_id
    r.local_path = Path("/out/video.mp4")
    return r


def _assert_no_numeric_credit_claim(output: str) -> None:
    numeric_credit_lines = [
        line
        for line in output.splitlines()
        if any(char.isdigit() for char in line)
        and re.search(r"\bcredit(?:s|\(s\))?", line, re.IGNORECASE)
    ]
    assert not numeric_credit_lines, f"numeric credit claim(s): {numeric_credit_lines}"


def _manifest(
    *,
    title: str = "T",
    project: str = "p",
    style: StyleSpec | None = None,
    characters: dict[str, Character] | None = None,
    scenes: tuple[Scene, ...] = (),
) -> MovieManifest:
    return MovieManifest(
        title=title,
        project=project,
        style=style if style is not None else StyleSpec(),
        characters=characters if characters is not None else {},
        scenes=scenes,
    )


_VALID_MANIFEST = """\
title = "My Film"
project = "proj-abc"

[[scenes]]
id = "intro"
action = "A wide panoramic shot"
framing = "wide"
aspect = "16:9"
duration = 8
"""


# ---------------------------------------------------------------------------
# gflow movie --help
# ---------------------------------------------------------------------------


class TestMovieHelp:
    def test_movie_group_help(self) -> None:
        runner = CliRunner()
        result = runner.invoke(cli_main, ["movie", "--help"])
        assert result.exit_code == 0
        assert "movie.toml" in result.output

    def test_run_help(self) -> None:
        runner = CliRunner()
        result = runner.invoke(cli_main, ["movie", "run", "--help"])
        assert result.exit_code == 0
        assert "--dry-run" in result.output
        assert "--fail-fast" in result.output
        assert "--stitch" in result.output

    def test_template_help(self) -> None:
        runner = CliRunner()
        result = runner.invoke(cli_main, ["movie", "template", "--help"])
        assert result.exit_code == 0
        assert "--force" in result.output


# ---------------------------------------------------------------------------
# gflow movie template
# ---------------------------------------------------------------------------


class TestMovieTemplate:
    def test_template_writes_file(self, tmp_path: Path) -> None:
        runner = CliRunner()
        out = tmp_path / "movie.toml"
        result = runner.invoke(cli_main, ["movie", "template", str(out)])
        assert result.exit_code == 0
        assert out.exists()
        content = out.read_text(encoding="utf-8")
        assert "[style]" in content
        assert "[[characters]]" in content
        assert "[[scenes]]" in content

    def test_template_default_path(self, tmp_path: Path) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem(temp_dir=tmp_path):
            result = runner.invoke(cli_main, ["movie", "template"])
            assert result.exit_code == 0
            assert Path("movie.toml").exists()

    def test_template_refuses_existing_without_force(self, tmp_path: Path) -> None:
        runner = CliRunner()
        out = tmp_path / "movie.toml"
        out.write_text("existing", encoding="utf-8")
        result = runner.invoke(cli_main, ["movie", "template", str(out)])
        assert result.exit_code == 1
        assert out.read_text(encoding="utf-8") == "existing"

    def test_template_force_overwrites(self, tmp_path: Path) -> None:
        runner = CliRunner()
        out = tmp_path / "movie.toml"
        out.write_text("old content", encoding="utf-8")
        result = runner.invoke(cli_main, ["movie", "template", "--force", str(out)])
        assert result.exit_code == 0
        assert "old content" not in out.read_text(encoding="utf-8")

    def test_generated_template_is_valid_manifest(self, tmp_path: Path) -> None:
        runner = CliRunner()
        out = tmp_path / "movie.toml"
        runner.invoke(cli_main, ["movie", "template", str(out)])
        m = MovieManifest.from_toml_path(out)
        assert m.title
        assert len(m.scenes) >= 1

    def test_template_names_no_model_flow_is_retiring(self, tmp_path: Path) -> None:
        """#1375 scenario 9: a copied template must keep working after Flow retires a model."""
        from gflow_cli.api.model_catalog import retires_on
        from gflow_cli.api.video import VideoModel

        out = tmp_path / "movie.toml"
        CliRunner().invoke(cli_main, ["movie", "template", str(out)])
        models = [s.model for s in MovieManifest.from_toml_path(out).scenes if s.model]
        assert models, "the template should show a per-scene model"
        leaving = [m for m in models if retires_on(VideoModel.from_cli(m))]
        assert leaving == []


# ---------------------------------------------------------------------------
# gflow movie run --dry-run
# ---------------------------------------------------------------------------


class TestMovieDryRun:
    def test_dry_run_prints_plan(self, tmp_path: Path) -> None:
        runner = CliRunner()
        manifest = _write_toml(tmp_path / "movie.toml", _VALID_MANIFEST)
        result = runner.invoke(cli_main, ["movie", "run", str(manifest), "--dry-run"])
        assert result.exit_code == 0
        assert "dry-run" in result.output.lower()
        assert "intro" in result.output

    def test_dry_run_shows_characters(self, tmp_path: Path) -> None:
        runner = CliRunner()
        toml = (
            'title = "F"\nproject = "p"\n'
            '[[characters]]\nname = "Alice"\nappearance = "x"\n'
            '[[scenes]]\nid = "s"\naction = "y"\n'
        )
        manifest = _write_toml(tmp_path / "movie.toml", toml)
        result = runner.invoke(cli_main, ["movie", "run", str(manifest), "--dry-run"])
        assert result.exit_code == 0
        assert "Alice" in result.output

    def test_dry_run_counts_new_and_stale_scenes_as_pending_operations(
        self, tmp_path: Path
    ) -> None:
        runner = CliRunner()
        toml = (
            'title = "F"\nproject = "p"\n'
            '[[scenes]]\nid = "completed"\naction = "Already rendered"\n'
            '[[scenes]]\nid = "stale"\naction = "Changed prompt"\n'
            '[[scenes]]\nid = "new"\naction = "Never rendered"\n'
        )
        manifest = _write_toml(tmp_path / "movie.toml", toml)
        done_clip = tmp_path / "completed.mp4"
        done_clip.write_bytes(b"mp4")
        state = MovieState(title="F", project="p")
        state.scenes["completed"] = SceneState(
            media_id="media-completed",
            flow_operation_id="op-completed",
            local_path=str(done_clip),
            status="completed",
        )
        state.scenes["stale"] = SceneState(
            media_id="media-stale",
            flow_operation_id="op-stale",
            local_path="/out/stale.mp4",
            status="completed",
            prompt="Previous composed prompt.",
        )
        state.save(MovieState.state_path_for(manifest))

        with patch("gflow_cli.services.movie_run.FlowApiClient") as mock_client:
            result = runner.invoke(cli_main, ["movie", "run", str(manifest), "--dry-run"])

        assert result.exit_code == 0
        completed_line = next(line for line in result.output.splitlines() if "'completed'" in line)
        stale_line = next(line for line in result.output.splitlines() if "'stale'" in line)
        new_line = next(line for line in result.output.splitlines() if "'new'" in line)
        assert "skip" in completed_line.lower()
        assert "re-run" in stale_line.lower()
        assert "pending" in new_line.lower()
        assert "2 pending video operations" in result.output
        assert "current cost" in result.output.lower()
        assert "Flow" in result.output
        assert "Estimated credits" not in result.output
        _assert_no_numeric_credit_claim(result.output)
        assert "one per scene" not in result.output.lower()
        mock_client.assert_not_called()

    def test_dry_run_rejects_unknown_scene_keys_1520(self, tmp_path: Path) -> None:
        """#1520: unknown scene keys like initial_frame/end_frame fail with exit 11."""
        runner = CliRunner()
        toml = (
            'title = "t"\nproject = "p"\n'
            '[style]\nlook = "natural travel photograph"\n'
            '[[scenes]]\nid = "s1"\naction = "A pavilion"\nframing = "wide"\n'
            'duration = 4\ninitial_frame = "in/a.jpg"\nend_frame = "in/b.jpg"\n'
        )
        manifest = _write_toml(tmp_path / "movie.toml", toml)
        result = runner.invoke(cli_main, ["movie", "run", str(manifest), "--dry-run"])
        assert result.exit_code == 11
        assert "initial_frame" in result.output
        assert "end_frame" in result.output
        assert "allowed fields" in result.output

    def test_dry_run_no_api_calls(self, tmp_path: Path) -> None:
        """Dry-run must not invoke FlowApiClient."""
        runner = CliRunner()
        manifest = _write_toml(tmp_path / "movie.toml", _VALID_MANIFEST)
        with patch("gflow_cli.services.movie_run.FlowApiClient") as mock_client:
            result = runner.invoke(cli_main, ["movie", "run", str(manifest), "--dry-run"])
        assert result.exit_code == 0
        mock_client.assert_not_called()

    def test_dry_run_shows_skip_for_completed_scene(self, tmp_path: Path) -> None:
        runner = CliRunner()
        manifest = _write_toml(tmp_path / "movie.toml", _VALID_MANIFEST)
        state_path = MovieState.state_path_for(manifest)
        state = MovieState(title="My Film", project="proj-abc")
        clip = tmp_path / "intro.mp4"
        clip.write_bytes(b"mp4")
        state.scenes["intro"] = SceneState(
            media_id="m1",
            flow_operation_id="op-1",
            local_path=str(clip),
            status="completed",
        )
        state.save(state_path)

        result = runner.invoke(cli_main, ["movie", "run", str(manifest), "--dry-run"])
        assert result.exit_code == 0
        assert "skip" in result.output.lower()

    def test_dry_run_marks_billed_scene_without_a_file_for_fetch_1717(self, tmp_path: Path) -> None:
        manifest = _write_toml(tmp_path / "movie.toml", _VALID_MANIFEST)
        state = MovieState(title="My Film", project="proj-abc")
        state.scenes["intro"] = SceneState(
            media_id="m1", flow_operation_id=None, local_path=None, status="completed"
        )
        state.save(MovieState.state_path_for(manifest))

        result = CliRunner().invoke(cli_main, ["movie", "run", str(manifest), "--dry-run"])

        assert result.exit_code == 0
        assert "fetch (billed, not downloaded)" in result.output
        assert "0 pending video operations" in result.output


# ---------------------------------------------------------------------------
# gflow movie run — manifest validation errors
# ---------------------------------------------------------------------------


class TestMovieRunValidation:
    def test_missing_manifest_exits_11(self, tmp_path: Path) -> None:
        runner = CliRunner()
        result = runner.invoke(
            cli_main, ["movie", "run", str(tmp_path / "nonexistent.toml"), "--dry-run"]
        )
        assert result.exit_code == 11

    def test_invalid_manifest_exits_11(self, tmp_path: Path) -> None:
        runner = CliRunner()
        manifest = _write_toml(tmp_path / "bad.toml", 'title = "T"\n# no project, no scenes\n')
        result = runner.invoke(cli_main, ["movie", "run", str(manifest), "--dry-run"])
        assert result.exit_code == 11


# ---------------------------------------------------------------------------
# gflow movie run — live execution path (mocked at CLI level)
# ---------------------------------------------------------------------------


class TestMovieRunLive:
    def test_live_path_resolves_profile_and_calls_run_with_handlers(self, tmp_path: Path) -> None:
        runner = CliRunner()
        manifest = _write_toml(tmp_path / "movie.toml", _VALID_MANIFEST)

        with (
            patch("gflow_cli.cli_movie._resolve_profile", return_value="default") as mock_resolve,
            patch("gflow_cli.cli_movie._make_provider_dir", return_value=tmp_path / "profile"),
            patch("gflow_cli.cli_movie.run_with_handlers") as mock_run,
        ):
            result = runner.invoke(cli_main, ["movie", "run", str(manifest)])

        assert result.exit_code == 0
        mock_resolve.assert_called_once()
        mock_run.assert_called_once()

    @pytest.mark.parametrize(("partial", "code"), [(True, 80), (False, 0)])
    def test_partial_run_exits_80_1717(self, tmp_path: Path, partial: bool, code: int) -> None:
        """#1717: some scenes delivered but not all exits 80, like a partial image run."""
        manifest = _write_toml(tmp_path / "movie.toml", _VALID_MANIFEST)

        with (
            patch("gflow_cli.cli_movie._resolve_profile", return_value="default"),
            patch("gflow_cli.cli_movie._make_provider_dir", return_value=tmp_path / "profile"),
            patch(
                "gflow_cli.cli_movie.run_movie",
                new=AsyncMock(return_value=MagicMock(partial=partial)),
            ),
        ):
            result = CliRunner().invoke(cli_main, ["movie", "run", str(manifest)])

        assert result.exit_code == code


# ---------------------------------------------------------------------------
# _print_summary
# ---------------------------------------------------------------------------


class TestPrintSummary:
    def test_single_scene_completed(self) -> None:
        from gflow_cli.services.movie_run import _print_summary

        manifest = _manifest(scenes=(Scene(id="s", action="x"),))
        state = MovieState(title="T", project="p")
        state.scenes["s"] = SceneState(
            media_id="m", flow_operation_id=None, local_path="gs://b/a.mp4", status="completed"
        )
        assert len(_print_summary(manifest=manifest, state=state)) == 1

    def test_multi_scene(self) -> None:
        from gflow_cli.services.movie_run import _print_summary

        manifest = _manifest(
            scenes=(Scene(id="s1", action="x"), Scene(id="s2", action="y")),
        )
        state = MovieState(title="T", project="p")
        for sid in ("s1", "s2"):
            state.scenes[sid] = SceneState(
                media_id=sid, flow_operation_id=None, local_path=f"s3://b/{sid}", status="completed"
            )
        assert len(_print_summary(manifest=manifest, state=state)) == 2

    def test_completed_without_media_id_or_file_is_not_delivered_1717(self) -> None:
        from gflow_cli.services.movie_run import _print_summary

        manifest = _manifest(scenes=(Scene(id="s", action="x"),))
        state = MovieState(title="T", project="p")
        state.scenes["s"] = SceneState(
            media_id="", flow_operation_id=None, local_path=None, status="completed"
        )
        assert _print_summary(manifest=manifest, state=state) == []

    def test_no_completed_scenes(self) -> None:
        from gflow_cli.services.movie_run import _print_summary

        manifest = _manifest(scenes=(Scene(id="s", action="x"),))
        assert _print_summary(manifest=manifest, state=MovieState(title="T", project="p")) == []


# ---------------------------------------------------------------------------
# run_movie — full async orchestrator
# ---------------------------------------------------------------------------


def _mock_client_cm() -> MagicMock:
    """Return a MagicMock that behaves as an async context manager."""
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=cm)
    cm.__aexit__ = AsyncMock(return_value=False)
    return cm


class TestRunMovieOrchestrator:
    async def test_quote_without_media_id_does_not_count_as_prior_work(
        self, tmp_path: Path
    ) -> None:
        from gflow_cli.api.credit_cap import CreditBudget
        from gflow_cli.services.movie_run import (
            MovieRunContext,
            _BriefSyncCache,
            _handle_scene_failure,
        )

        scene = Scene(id="s1", action="first scene")
        manifest = _manifest(scenes=(scene,))
        context = MovieRunContext(
            manifest,
            MovieState(title="T", project="p"),
            tmp_path / "state.json",
            "default",
            tmp_path,
            tmp_path,
            _BriefSyncCache(),
            CreditBudget(None),
        )
        error = UiSelectorDriftError(
            detail="scene failed after quote", charged="no", retryable=True
        )
        error.quoted_credits = 5

        _handle_scene_failure(error, scene, "prompt", (), context, [])

        assert error.charged == "no"
        assert error.retryable is True

    async def test_failed_scene_media_counts_as_prior_work_for_later_drift(
        self, tmp_path: Path
    ) -> None:
        from gflow_cli.api.credit_cap import CreditBudget
        from gflow_cli.services.movie_run import MovieRunContext, _BriefSyncCache, _run_one_scene

        first = Scene(id="s1", action="first scene")
        second = Scene(id="s2", action="second scene")
        manifest = _manifest(scenes=(first, second))
        state = MovieState(title="T", project="p")
        context = MovieRunContext(
            manifest,
            state,
            tmp_path / "state.json",
            "default",
            tmp_path,
            tmp_path,
            _BriefSyncCache(),
            CreditBudget(None),
        )
        billed_failure = UiSelectorDriftError(detail="generation poll failed", charged="no")
        billed_failure.completed_media_ids = ["scene-1-paid"]
        drift = UiSelectorDriftError(detail="scene model selector drift", charged="no")
        run_media_ids: list[str] = []

        with (
            patch("gflow_cli.services.movie_run._sync_scene_instructions", new=AsyncMock()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(side_effect=[billed_failure, drift]),
            ),
        ):
            await _run_one_scene(
                client=MagicMock(),
                recorder=MagicMock(),
                scene=first,
                context=context,
                generated_any=False,
                run_media_ids=run_media_ids,
                continue_on_error=True,
            )
            await _run_one_scene(
                client=MagicMock(),
                recorder=MagicMock(),
                scene=second,
                context=context,
                generated_any=True,
                run_media_ids=run_media_ids,
                continue_on_error=True,
            )

        assert run_media_ids == ["scene-1-paid"]
        assert (drift.charged, drift.next_action, drift.retryable) == ("yes", "none", None)

    async def test_resumed_character_patch_does_not_count_as_billed_this_run(
        self, tmp_path: Path
    ) -> None:
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(
            characters={"Hero": Character(name="Hero", identity="entity", face_prompt="face")},
            scenes=(Scene(id="s", action="x"),),
        )
        state = MovieState(title="T", project="p")
        state_path = tmp_path / "m-state.json"
        drift = UiSelectorDriftError(detail="pre-submit drift", charged="no")

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch(
                "gflow_cli.services.movie_run._create_character", new=AsyncMock(return_value=False)
            ),
            patch("gflow_cli.services.movie_run._generate_scene", new=AsyncMock(side_effect=drift)),
            pytest.raises(UiSelectorDriftError),
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "p",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        assert drift.charged == "no"

    async def test_later_scene_drift_reconciles_prior_scene_charge(self, tmp_path: Path) -> None:
        from gflow_cli.api.credit_cap import CreditBudget
        from gflow_cli.services.movie_run import MovieRunContext, _BriefSyncCache, _run_one_scene

        scene = Scene(id="s2", action="second scene")
        manifest = _manifest(scenes=(scene,))
        state = MovieState(title="T", project="p")
        context = MovieRunContext(
            manifest=manifest,
            state=state,
            state_path=tmp_path / "state.json",
            profile_name="default",
            profile_dir=tmp_path,
            out_dir=tmp_path,
            brief_cache=_BriefSyncCache(),
            budget=CreditBudget(None),
        )
        error = UiSelectorDriftError(detail="scene model selector drift", charged="no")
        with (
            patch("gflow_cli.services.movie_run._sync_scene_instructions", new=AsyncMock()),
            patch("gflow_cli.services.movie_run._generate_scene", new=AsyncMock(side_effect=error)),
            patch("asyncio.sleep", new=AsyncMock()),
            pytest.raises(UiSelectorDriftError) as info,
        ):
            await _run_one_scene(
                client=MagicMock(),
                recorder=MagicMock(),
                scene=scene,
                context=context,
                generated_any=True,
                run_media_ids=["scene-1-media"],
                continue_on_error=False,
            )

        assert info.value.charged == "yes"
        assert info.value.next_action == "none"

    async def test_happy_path_no_characters(self, tmp_path: Path) -> None:
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s", action="x"),))
        state = MovieState(title="T", project="p")
        state_path = tmp_path / "m-state.json"

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as mock_recorder_cls,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(return_value=_make_video_result()),
            ),
        ):
            mock_recorder_cls.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        assert state.scenes["s"].status == "completed"
        assert state.scenes["s"].flow_operation_id == "op-1"
        assert state_path.exists()

    async def test_run_movie_writes_handoff_and_composes_prompt(self, tmp_path: Path) -> None:
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(
            style=StyleSpec(look="ink", negative="no text"),
            characters={"Stickman": Character(name="Stickman", appearance="round head")},
            scenes=(
                Scene(
                    id="s1",
                    action="walks",
                    framing="wide",
                    characters=("Stickman",),
                    duration=8,
                ),
            ),
        )
        state = MovieState(title="T", project="p")
        state_path = tmp_path / "m-state.json"
        captured: dict[str, object] = {}

        async def fake_generate(**kwargs: object) -> MagicMock:
            captured["prompt"] = kwargs.get("prompt")
            return _make_video_result()

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(side_effect=fake_generate),
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "p",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        # Prompt was composed and passed to _generate_scene.
        assert captured["prompt"]
        assert "Round head" in str(captured["prompt"])

        handoff = tmp_path / "m-handoff.json"
        assert handoff.exists()
        data = json.loads(handoff.read_text(encoding="utf-8"))
        assert data["schema_version"] == 1
        assert data["clips"][0]["id"] == "s1"

    async def test_skips_completed_scene(self, tmp_path: Path) -> None:
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s", action="x"),))
        state = MovieState(title="T", project="p")
        clip = tmp_path / "v.mp4"
        clip.write_bytes(b"mp4")
        state.scenes["s"] = SceneState(
            media_id="m",
            flow_operation_id="op-old",
            local_path=str(clip),
            status="completed",
        )
        state_path = tmp_path / "m-state.json"
        mock_generate = AsyncMock()
        mock_fetch = AsyncMock()

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as mock_recorder_cls,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._generate_scene", new=mock_generate),
            patch("gflow_cli.services.movie_run.recover_clip", new=mock_fetch),
        ):
            mock_recorder_cls.open.return_value = MagicMock()
            result = await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        mock_generate.assert_not_called()
        mock_fetch.assert_not_called()
        assert result.partial is False

    @pytest.mark.parametrize("local_path", [None, "deleted.mp4"])
    async def test_refetches_billed_scene_without_a_local_file_1717(
        self, tmp_path: Path, local_path: str | None
    ) -> None:
        """#1717: a billed scene with no clip on disk is fetched by media id, never re-submitted."""
        from gflow_cli.api.transports.migrated_recover import RecoveredClip
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s2", action="x"),))
        state = MovieState(title="T", project="p")
        state.scenes["s2"] = SceneState(
            media_id="m2",
            flow_operation_id=None,
            local_path=str(tmp_path / local_path) if local_path else None,
            status="completed",
        )
        state_path = tmp_path / "m-state.json"
        out_dir = tmp_path / "out"
        fetched = out_dir / "m2.mp4"
        mock_generate = AsyncMock()

        async def fake_recover(page: object, **kwargs: object) -> RecoveredClip:
            fetched.parent.mkdir(parents=True, exist_ok=True)
            fetched.write_bytes(b"clip")
            return RecoveredClip(media_id="m2", workflow_id="wf-2", path=fetched, bytes=4)

        mock_fetch = AsyncMock(side_effect=fake_recover)
        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._generate_scene", new=mock_generate),
            patch("gflow_cli.services.movie_run.recover_clip", new=mock_fetch),
        ):
            rec.open.return_value = MagicMock()
            result = await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=out_dir,
                continue_on_error=True,
            )

        mock_generate.assert_not_called()
        assert mock_fetch.await_args is not None
        assert mock_fetch.await_args.kwargs["media_id"] == "m2"
        assert mock_fetch.await_args.kwargs["project_id"] == "p"
        assert state.scenes["s2"].local_path == str(fetched)
        assert state.scenes["s2"].flow_operation_id == "wf-2"
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        assert saved["scenes"]["s2"]["local_path"] == str(fetched)
        assert result.partial is False

    async def test_failed_refetch_reports_billed_not_downloaded_1717(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """#1717: a failed fetch keeps the scene billed-not-downloaded; the run is partial."""
        from gflow_cli.exceptions import WireFormatError
        from gflow_cli.services.movie_run import run_movie

        clip = tmp_path / "s1.mp4"
        clip.write_bytes(b"mp4")
        manifest = _manifest(scenes=(Scene(id="s1", action="x"), Scene(id="s2", action="y")))
        state = MovieState(title="T", project="p")
        state.scenes["s1"] = SceneState(
            media_id="m1", flow_operation_id="w1", local_path=str(clip), status="completed"
        )
        state.scenes["s2"] = SceneState(
            media_id="m2", flow_operation_id=None, local_path=None, status="completed"
        )
        mock_generate = AsyncMock()
        failure = WireFormatError(detail="no signed URL for the clip", route="as29s")

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._generate_scene", new=mock_generate),
            patch("gflow_cli.services.movie_run.recover_clip", new=AsyncMock(side_effect=failure)),
        ):
            rec.open.return_value = MagicMock()
            result = await run_movie(
                manifest=manifest,
                state=state,
                state_path=tmp_path / "m-state.json",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        mock_generate.assert_not_called()
        assert state.scenes["s2"].status == "completed"
        assert state.scenes["s2"].local_path is None
        assert result.partial is True
        out = capsys.readouterr().out
        assert "billed, not downloaded" in out
        assert "m2" in out

    async def test_billed_clip_is_fetched_even_when_a_later_scene_hits_the_cap_1717(
        self, tmp_path: Path
    ) -> None:
        """#1717: a cap refusal on a new scene must not strand an earlier billed clip."""
        from gflow_cli.api.transports.migrated_recover import RecoveredClip
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s1", action="x"), Scene(id="s2", action="y")))
        state = MovieState(title="T", project="p")
        state.scenes["s1"] = SceneState(
            media_id="m1", flow_operation_id=None, local_path=None, status="completed"
        )
        fetched = tmp_path / "m1.mp4"
        fetched.write_bytes(b"clip")
        clip = RecoveredClip(media_id="m1", workflow_id="w1", path=fetched, bytes=4)

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._sync_scene_instructions", new=AsyncMock()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(side_effect=CreditCapExceededError(quoted=8, max_credits=2)),
            ),
            patch("gflow_cli.services.movie_run.recover_clip", new=AsyncMock(return_value=clip)),
            pytest.raises(CreditCapExceededError),
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=tmp_path / "m-state.json",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        assert state.scenes["s1"].local_path == str(fetched)

    async def test_cap_on_an_earlier_scene_still_fetches_a_later_billed_one_1717(
        self, tmp_path: Path
    ) -> None:
        """#1717: fetch candidates are collected before a cap stop can end the scan."""
        from gflow_cli.api.transports.migrated_recover import RecoveredClip
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s1", action="x"), Scene(id="s2", action="y")))
        state = MovieState(title="T", project="p")
        state.scenes["s2"] = SceneState(
            media_id="m2", flow_operation_id=None, local_path=None, status="completed"
        )
        fetched = tmp_path / "m2.mp4"
        fetched.write_bytes(b"clip")
        clip = RecoveredClip(media_id="m2", workflow_id="w2", path=fetched, bytes=4)

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._sync_scene_instructions", new=AsyncMock()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(side_effect=CreditCapExceededError(quoted=8, max_credits=2)),
            ),
            patch("gflow_cli.services.movie_run.recover_clip", new=AsyncMock(return_value=clip)),
            pytest.raises(CreditCapExceededError),
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=tmp_path / "m-state.json",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        assert state.scenes["s2"].local_path == str(fetched)

    def test_a_directory_is_not_a_delivered_clip_1717(self, tmp_path: Path) -> None:
        from gflow_cli.services.movie_run import _print_summary

        manifest = _manifest(scenes=(Scene(id="s", action="x"),))
        state = MovieState(title="T", project="p")
        state.scenes["s"] = SceneState(
            media_id="m", flow_operation_id=None, local_path=str(tmp_path), status="completed"
        )

        assert _print_summary(manifest=manifest, state=state) == []

    async def test_nothing_delivered_error_carries_the_billed_ids_1717(
        self, tmp_path: Path
    ) -> None:
        """#1717: the raised first error still reports what this run billed."""
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s1", action="x"), Scene(id="s2", action="y")))
        unbilled = UiSelectorDriftError(detail="composer drift", charged="no")
        billed = UiSelectorDriftError(detail="download failed", charged="no")
        billed.completed_media_ids = ["m2"]

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._sync_scene_instructions", new=AsyncMock()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(side_effect=[unbilled, billed]),
            ),
            patch("asyncio.sleep", new=AsyncMock()),
            pytest.raises(UiSelectorDriftError) as info,
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=MovieState(title="T", project="p"),
                state_path=tmp_path / "m-state.json",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        assert info.value is unbilled
        assert info.value.completed_media_ids == ["m2"]
        assert info.value.charged == "yes"

    async def test_content_safety_refusal_is_failed_not_fetchable_1717(
        self, tmp_path: Path
    ) -> None:
        """#1717: a render Flow refused rendered nothing, so the scene is not fetched forever."""
        from gflow_cli.api.credit_cap import CreditBudget
        from gflow_cli.services.movie_run import (
            MovieRunContext,
            _BriefSyncCache,
            _handle_scene_failure,
        )

        scene = Scene(id="s", action="x")
        state = MovieState(title="T", project="p")
        context = MovieRunContext(
            _manifest(scenes=(scene,)),
            state,
            tmp_path / "state.json",
            "default",
            tmp_path,
            tmp_path,
            _BriefSyncCache(),
            CreditBudget(None),
        )
        refused = ContentPolicyError("video generation failed: SAFETY")
        refused.completed_media_ids = ["m-refused"]

        _handle_scene_failure(refused, scene, "prompt", (), context, [])

        assert state.scenes["s"].status == "failed"

    async def test_fetch_file_error_is_typed_and_runs_after_generation_1717(
        self, tmp_path: Path
    ) -> None:
        """#1717: a disk error on fetch is a typed download error; fetches run last."""
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s1", action="x"), Scene(id="s2", action="y")))
        state = MovieState(title="T", project="p")
        state.scenes["s1"] = SceneState(
            media_id="m1", flow_operation_id=None, local_path=None, status="completed"
        )
        calls: list[str] = []

        async def generate(**kwargs: object) -> object:
            calls.append("generate")
            raise UiSelectorDriftError(detail="composer drift", charged="no")

        async def fetch(page: object, **kwargs: object) -> object:
            calls.append("fetch")
            raise PermissionError("read-only disk")

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._sync_scene_instructions", new=AsyncMock()),
            patch(
                "gflow_cli.services.movie_run._generate_scene", new=AsyncMock(side_effect=generate)
            ),
            patch("gflow_cli.services.movie_run.recover_clip", new=AsyncMock(side_effect=fetch)),
            patch("asyncio.sleep", new=AsyncMock()),
            pytest.raises(UiSelectorDriftError),
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=tmp_path / "m-state.json",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        assert calls == ["generate", "fetch"]
        assert state.scenes["s1"].local_path is None

    async def test_only_fetch_failure_raises_a_typed_download_error_1717(
        self, tmp_path: Path
    ) -> None:
        from gflow_cli.errors import MediaDownloadError
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s1", action="x"),))
        state = MovieState(title="T", project="p")
        state.scenes["s1"] = SceneState(
            media_id="m1", flow_operation_id=None, local_path=None, status="completed"
        )
        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch(
                "gflow_cli.services.movie_run.recover_clip",
                new=AsyncMock(side_effect=TimeoutError()),
            ),
            pytest.raises(MediaDownloadError) as info,
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=tmp_path / "m-state.json",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        assert info.value.media_id == "m1"
        assert info.value.charged == "yes"

    async def test_run_with_nothing_delivered_raises_the_scene_error_1717(
        self, tmp_path: Path
    ) -> None:
        """#1717: when no scene is delivered the run is a failure with the scene's typed error."""
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s", action="x"),))
        error = UiSelectorDriftError(detail="composer drift", charged="no")

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._generate_scene", new=AsyncMock(side_effect=error)),
            pytest.raises(UiSelectorDriftError),
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=MovieState(title="T", project="p"),
                state_path=tmp_path / "m-state.json",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

    async def test_continue_on_error_records_failure(self, tmp_path: Path) -> None:
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s", action="x"),))
        state = MovieState(title="T", project="p")
        state_path = tmp_path / "m-state.json"

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as mock_recorder_cls,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(side_effect=RuntimeError("API down")),
            ),
            pytest.raises(RuntimeError, match="API down"),
        ):
            mock_recorder_cls.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        assert state.scenes["s"].status == "failed"

    async def test_fail_fast_propagates_exception(self, tmp_path: Path) -> None:
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s", action="x"),))
        state = MovieState(title="T", project="p")
        state_path = tmp_path / "m-state.json"

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as mock_recorder_cls,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(side_effect=RuntimeError("API down")),
            ),
            pytest.raises(RuntimeError, match="API down"),
        ):
            mock_recorder_cls.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=False,
            )

    async def test_fail_fast_lists_prior_and_accepted_scenes(self, tmp_path: Path) -> None:
        from gflow_cli.api.transports.migrated_composer import attach_submit_evidence
        from gflow_cli.errors import TransportTimeoutError
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(scenes=(Scene(id="s1", action="x"), Scene(id="s2", action="y")))
        state = MovieState(title="T", project="p")
        error = TransportTimeoutError("poll timed out")
        attach_submit_evidence(error, quoted_credits=None, started_ids=["media-2"])
        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder"),
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(side_effect=[_make_video_result(), error]),
            ),
            patch("asyncio.sleep", new=AsyncMock()),
            pytest.raises(TransportTimeoutError) as caught,
        ):
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=tmp_path / "state.json",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=False,
            )
        assert caught.value.to_problem_details()["completed_media_ids"] == ["media-1", "media-2"]
        assert state.scenes["s2"].media_id == "media-2"

    async def test_two_scene_run_does_not_crash_on_cooldown(self, tmp_path: Path) -> None:
        """Regression: the reCAPTCHA cooldown on scene 2+ must not NameError."""
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(
            scenes=(Scene(id="s1", action="x"), Scene(id="s2", action="y")),
        )
        state = MovieState(title="T", project="p")
        state_path = tmp_path / "m-state.json"

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as mock_recorder_cls,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(return_value=_make_video_result()),
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_recorder_cls.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        assert state.scenes["s1"].status == "completed"
        assert state.scenes["s2"].status == "completed"

    async def test_resume_generates_first_new_scene(self, tmp_path: Path) -> None:
        """Regression: on resume, the first NEW scene must generate (not crash
        on the cooldown triggered by the resumed completed scene)."""
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(
            scenes=(Scene(id="s1", action="x"), Scene(id="s2", action="y")),
        )
        state = MovieState(title="T", project="p")
        clip = tmp_path / "v.mp4"
        clip.write_bytes(b"mp4")
        state.scenes["s1"] = SceneState(
            media_id="m",
            flow_operation_id="op-old",
            local_path=str(clip),
            status="completed",
        )
        state_path = tmp_path / "m-state.json"
        gen = AsyncMock(return_value=_make_video_result())

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as mock_recorder_cls,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._generate_scene", new=gen),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            mock_recorder_cls.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        gen.assert_awaited_once()  # s1 skipped, s2 generated
        assert state.scenes["s2"].status == "completed"


# ---------------------------------------------------------------------------
# _generate_scene
# ---------------------------------------------------------------------------


class TestGenerateScene:
    async def test_t2v_calls_generate_video(self, tmp_path: Path) -> None:
        from gflow_cli.services.movie_run import _generate_scene

        scene = Scene(id="s", action="a beautiful sunset", duration=8)
        mock_client = AsyncMock()
        mock_result = _make_video_result()
        mock_client.generate_video.return_value = mock_result

        with patch("gflow_cli.services.movie_run.cloud_info_from_path", return_value=None):
            result = await _generate_scene(
                client=mock_client,
                recorder=MagicMock(),
                scene=scene,
                prompt="A beautiful sunset.",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
            )

        assert result is mock_result
        mock_client.generate_video.assert_called_once()
        call_kwargs = mock_client.generate_video.call_args.kwargs
        assert call_kwargs["req"].mode.value == "t2v"
        assert call_kwargs["req"].prompt == "A beautiful sunset."

    async def test_character_scene_without_refs_is_t2v_in_p1(self, tmp_path: Path) -> None:
        """P1 is text-identity: a named-character scene with no reference
        entities submits as T2V (character is embedded in the prompt)."""
        from gflow_cli.services.movie_run import _generate_scene

        scene = Scene(id="s", action="x", characters=("Alice",))
        mock_client = AsyncMock()
        mock_client.generate_video.return_value = _make_video_result()

        with patch("gflow_cli.services.movie_run.cloud_info_from_path", return_value=None):
            await _generate_scene(
                client=mock_client,
                recorder=MagicMock(),
                scene=scene,
                prompt="Alice walks.",
                reference_entities=(),  # P1 text identity
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
            )

        call_kwargs = mock_client.generate_video.call_args.kwargs
        assert call_kwargs["req"].mode.value == "t2v"

    async def test_failed_video_raises_a_typed_reconcile_error(self, tmp_path: Path) -> None:
        from gflow_cli.services.movie_run import _generate_scene

        scene = Scene(id="s", action="x")
        mock_client = AsyncMock()
        failed = _make_video_result(succeeded=False)
        failed.status.failure_reasons = ["quota exceeded"]
        mock_client.generate_video.return_value = failed

        with (
            patch("gflow_cli.services.movie_run.cloud_info_from_path", return_value=None),
            pytest.raises(FlowApiError, match="quota exceeded") as info,
        ):
            await _generate_scene(
                client=mock_client,
                recorder=MagicMock(),
                scene=scene,
                prompt="x.",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
            )
        # #1717: typed, so a single failed scene is not reported as an unexpected crash.
        assert info.value.next_action == "reconcile"

    async def test_on_started_datastore_error_is_silent(self, tmp_path: Path) -> None:
        from gflow_cli.errors import DataStoreError
        from gflow_cli.services.movie_run import _generate_scene

        scene = Scene(id="s", action="x")
        mock_result = _make_video_result()

        async def fake_generate(**kwargs: object) -> MagicMock:
            on_started = kwargs.get("on_started")
            if callable(on_started):
                on_started(MagicMock())
            return mock_result

        mock_recorder = MagicMock()
        mock_recorder.record_started_video.side_effect = DataStoreError("db fail")
        mock_client = AsyncMock()
        mock_client.generate_video = AsyncMock(side_effect=fake_generate)

        with patch("gflow_cli.services.movie_run.cloud_info_from_path", return_value=None):
            result = await _generate_scene(
                client=mock_client,
                recorder=mock_recorder,
                scene=scene,
                prompt="x.",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
            )

        assert result is mock_result

    async def test_completed_datastore_error_is_silent(self, tmp_path: Path) -> None:
        from gflow_cli.errors import DataStoreError
        from gflow_cli.services.movie_run import _generate_scene

        scene = Scene(id="s", action="x")
        mock_result = _make_video_result()
        mock_recorder = MagicMock()
        mock_recorder.record_completed_video.side_effect = DataStoreError("db fail")
        mock_client = AsyncMock()
        mock_client.generate_video.return_value = mock_result

        with patch("gflow_cli.services.movie_run.cloud_info_from_path", return_value=None):
            result = await _generate_scene(
                client=mock_client,
                recorder=mock_recorder,
                scene=scene,
                prompt="x.",
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
            )

        assert result is mock_result

    async def test_entity_scene_passes_entities_to_request(self, tmp_path: Path) -> None:
        """_generate_scene forwards reference_entities AND reference_entity_names
        to GenerateVideoRequest and sets mode=R2V when entities are present
        (spec §8 / regression guard for the 'entities accepted but not wired to
        DTO' bug, and the live-e2e bug where the picker searched by UUID instead
        of display name)."""
        from gflow_cli.api.video import Mode
        from gflow_cli.services.movie_run import _generate_scene

        scene = Scene(id="s", action="stands tall", characters=("Hero",))
        mock_client = AsyncMock()
        mock_client.generate_video.return_value = _make_video_result()

        with patch("gflow_cli.services.movie_run.cloud_info_from_path", return_value=None):
            await _generate_scene(
                client=mock_client,
                recorder=MagicMock(),
                scene=scene,
                prompt="Hero stands tall.",
                reference_entities=("ent-9",),
                reference_entity_names=("Stickman",),
                profile_name="default",
                profile_dir=tmp_path / "profile",
                out_dir=tmp_path / "out",
            )

        call_kwargs = mock_client.generate_video.call_args.kwargs
        req = call_kwargs["req"]
        assert req.reference_entities == ("ent-9",), (
            "reference_entities must be forwarded to GenerateVideoRequest "
            "so the transport can attach entity references"
        )
        assert req.reference_entity_names == ("Stickman",), (
            "reference_entity_names must be forwarded to GenerateVideoRequest "
            "so the UI picker selects tiles by display name, not UUID"
        )
        assert req.mode is Mode.R2V, "entity scene must flip to R2V mode"


# ---------------------------------------------------------------------------
# _ffmpeg_concat / --stitch
# ---------------------------------------------------------------------------


class TestStitch:
    def test_ffmpeg_concat_skips_when_no_ffmpeg(self, tmp_path: Path) -> None:
        from gflow_cli.services.movie_run import _ffmpeg_concat

        out = tmp_path / "preview.mp4"
        with patch("gflow_cli.services.movie_run.shutil.which", return_value=None):
            _ffmpeg_concat([tmp_path / "a.mp4", tmp_path / "b.mp4"], out)
        assert not out.exists()

    def test_ffmpeg_concat_invokes_subprocess(self, tmp_path: Path) -> None:
        from gflow_cli.services.movie_run import _ffmpeg_concat

        out = tmp_path / "preview.mp4"
        with (
            patch("gflow_cli.services.movie_run.shutil.which", return_value="/usr/bin/ffmpeg"),
            patch("gflow_cli.services.movie_run.subprocess.run") as mock_run,
        ):
            _ffmpeg_concat([tmp_path / "a.mp4", tmp_path / "b.mp4"], out)
        mock_run.assert_called_once()
        argv = mock_run.call_args.args[0]
        assert argv[0] == "/usr/bin/ffmpeg"
        assert "concat" in argv


# ---------------------------------------------------------------------------
# P2: native (entity) identity wiring
# ---------------------------------------------------------------------------


class TestEntityIdentity:
    async def test_entity_scene_passes_reference_entities(self, tmp_path: Path) -> None:
        """A scene naming an entity-identity character (entity_id pre-seeded in
        state) flips to the entity path: _generate_scene is awaited with the
        resolved entity id."""
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(
            characters={
                "Hero": Character(
                    name="Hero",
                    identity="entity",
                    face_prompt="a heroic face",
                    voice="Charon",
                )
            },
            scenes=(Scene(id="s", action="stands tall", characters=("Hero",)),),
        )
        state = MovieState(title="T", project="p")
        # Pre-seed the created entity so no creation phase runs.
        state.characters["Hero"] = CharacterState(entity_id="ent-9", image_paths=[])
        state_path = tmp_path / "m-state.json"
        gen = AsyncMock(return_value=_make_video_result())

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._generate_scene", new=gen),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "p",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        gen.assert_awaited_once()
        assert gen.call_args.kwargs["reference_entities"] == ("ent-9",)
        assert gen.call_args.kwargs["reference_entity_names"] == ("Hero",), (
            "run_movie must pass character display names so the UI picker "
            "can select tiles by name instead of UUID"
        )
        assert state.scenes["s"].consistency_method == "entity"

    async def test_missing_entity_id_fails_loud(self, tmp_path: Path) -> None:
        """An entity-identity character with no created entity_id in state must
        fail loud (not silently drop the reference). Under fail-fast the
        ConfigurationError propagates out of the run."""
        from gflow_cli.errors import ConfigurationError
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(
            characters={"Hero": Character(name="Hero", identity="entity", face_prompt="a face")},
            scenes=(Scene(id="s", action="x", characters=("Hero",)),),
        )
        state = MovieState(title="T", project="p")  # no entity created for Hero
        state_path = tmp_path / "m-state.json"

        with (  # noqa: SIM117
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run._create_character", new=AsyncMock()),
            patch("gflow_cli.services.movie_run._generate_scene", new=AsyncMock()) as gen,
            patch("asyncio.sleep", new=AsyncMock()),
            pytest.raises(ConfigurationError, match="entity"),
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "p",
                out_dir=tmp_path / "out",
                continue_on_error=False,  # fail-fast: re-raise
            )
        gen.assert_not_awaited()  # never generated with a dropped reference

    async def test_creation_phase_forwards_voice(self, tmp_path: Path) -> None:
        """The Phase-1 creation loop calls character_create forwarding the
        manifest character's embedded voice (council C2)."""
        from gflow_cli.api.character import CharacterCreateResult
        from gflow_cli.services.movie_run import run_movie

        manifest = _manifest(
            characters={
                "Hero": Character(
                    name="Hero",
                    identity="entity",
                    face_prompt="a heroic face",
                    body_prompt="a heroic body",
                    voice="alnilam",
                )
            },
            scenes=(Scene(id="s", action="x", characters=("Hero",)),),
        )
        state = MovieState(title="T", project="p")
        state_path = tmp_path / "m-state.json"

        create_mock = AsyncMock(
            return_value=CharacterCreateResult(
                entity_id="ent-new",
                project_id="p",
                workflow_ids=(),
                primary_media_ids=(),
                name="Hero",
                voice="alnilam",
                image_paths=("/out/face.png", "/out/body.png"),
            )
        )

        with (
            patch("gflow_cli.services.movie_run.get_settings"),
            patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
            patch("gflow_cli.services.movie_run.FlowApiClient", return_value=_mock_client_cm()),
            patch("gflow_cli.services.movie_run.character_create", new=create_mock),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(return_value=_make_video_result()),
            ),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            rec.open.return_value = MagicMock()
            await run_movie(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name="default",
                profile_dir=tmp_path / "p",
                out_dir=tmp_path / "out",
                continue_on_error=True,
            )

        create_mock.assert_awaited_once()
        assert create_mock.call_args.kwargs["voice"] == "alnilam"
        assert create_mock.call_args.kwargs["name"] == "Hero"
        # Body prompt present -> a body request was built.
        assert create_mock.call_args.kwargs["body"] is not None
        # Entity id was persisted to state for downstream scene resolution.
        assert state.characters["Hero"].entity_id == "ent-new"


class TestFormatSceneLine:
    def test_format_scene_line_escapes_brackets_for_rich(self) -> None:
        from gflow_cli.cli_movie import _format_scene_line
        from gflow_cli.composition import Scene, StyleSpec

        # T2V scene (no characters)
        s1 = Scene(id="s1", action="A", framing="medium", duration=4)
        line = _format_scene_line(s1, StyleSpec(), done=False, stale=False)
        assert "\\[t2v]" in line
        assert "refs=" not in line

        # R2V scene (with characters)
        s2 = Scene(id="s2", action="B", framing="wide", duration=8, characters=("Hero",))
        line2 = _format_scene_line(s2, StyleSpec(), done=False, stale=False)
        assert "\\[r2v]" in line2
        assert "refs=\\[Hero]" in line2

    def test_dry_run_never_calls_an_unconfirmed_scene_done(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A scene Flow refused with the IP filter has no clip (#2232)."""
        from gflow_cli.cli_movie import _print_plan
        from gflow_cli.composition import Scene, StyleSpec
        from gflow_cli.movie_manifest import MovieManifest, MovieState, SceneState

        manifest = MovieManifest(
            title="T",
            project="p",
            style=StyleSpec(),
            characters={},
            scenes=(Scene(id="s1", action="A"),),
        )
        state = MovieState(title="T", project="p")
        state.scenes["s1"] = SceneState(
            media_id="", flow_operation_id=None, local_path=None, status="submitting"
        )

        _print_plan(manifest, state)

        out = capsys.readouterr().out
        assert "unconfirmed" in out and "(done)" not in out


class TestMovieInstructionsSync:
    @pytest.mark.asyncio
    async def test_sync_scene_instructions(self) -> None:
        from gflow_cli.api.image import AgentInstruction, ProjectBrief
        from gflow_cli.services.movie_run import _BriefSyncCache, _sync_scene_instructions

        # Mock client
        client = AsyncMock()
        existing_card = AgentInstruction(
            id="card-1",
            title="Crayon style",
            text="drawings",
            enabled=True,
        )
        client.get_agent_info = AsyncMock(
            return_value=ProjectBrief(
                enabled=True,
                cards=(existing_card,),
                agent_toggle_state=None,
            )
        )
        client.patch_agent_info = AsyncMock()

        # Input manifest instructions
        global_cards = (
            ManifestCard(title="Crayon style", text="drawings", ref=(), enabled=True),
            ManifestCard(title="Retro look", text="seventies style", enabled=True),
        )
        scene_inst = SceneInstructions(
            disable=("Crayon style",), card=(ManifestCard(title="Atmosphere", text="heavy fog"),)
        )

        with patch(
            "gflow_cli.cli_instructions.classify_refs", new=AsyncMock(return_value=((), ()))
        ):
            await _sync_scene_instructions(
                client=client,
                project_id="proj-abc",
                global_cards=global_cards,
                scene_inst=scene_inst,
                cache=_BriefSyncCache(),
            )

        client.get_agent_info.assert_awaited_once_with("proj-abc")
        client.patch_agent_info.assert_awaited_once()
        args, kwargs = client.patch_agent_info.call_args
        assert kwargs["enabled"] is True
        cards = kwargs["cards"]
        assert len(cards) == 3
        # Crayon style should be disabled, retro enabled, atmosphere added
        # Ensure card-1 ID is preserved for Crayon style
        assert cards[0].title == "Crayon style"
        assert cards[0].enabled is False
        assert cards[0].id == "card-1"

        assert cards[1].title == "Retro look"
        assert cards[1].enabled is True
        assert cards[1].id == ""

        assert cards[2].title == "Atmosphere"
        assert cards[2].enabled is True
        assert cards[2].id == ""

    @pytest.mark.asyncio
    async def test_sync_skips_when_card_set_unchanged(self) -> None:
        """A shared cache makes an identical second sync a no-op (no re-upload/PATCH)."""
        from gflow_cli.api.image import ProjectBrief
        from gflow_cli.services.movie_run import _BriefSyncCache, _sync_scene_instructions

        client = AsyncMock()
        client.get_agent_info = AsyncMock(
            return_value=ProjectBrief(enabled=True, cards=(), agent_toggle_state=None)
        )
        client.patch_agent_info = AsyncMock()

        global_cards = (ManifestCard(title="Crayon style", text="drawings", enabled=True),)
        cache = _BriefSyncCache()

        with patch(
            "gflow_cli.cli_instructions.classify_refs", new=AsyncMock(return_value=((), ()))
        ):
            # First scene: syncs (one fetch + one PATCH).
            await _sync_scene_instructions(
                client=client,
                project_id="proj-abc",
                global_cards=global_cards,
                scene_inst=None,
                cache=cache,
            )
            # Second scene with the identical effective set: skipped entirely.
            await _sync_scene_instructions(
                client=client,
                project_id="proj-abc",
                global_cards=global_cards,
                scene_inst=None,
                cache=cache,
            )

        client.get_agent_info.assert_awaited_once()
        client.patch_agent_info.assert_awaited_once()
        assert cache.signature is not None


class TestMovieOutputDirResolution:
    """#1516: default output_dir for `gflow movie run` resolves under videos/."""

    def test_default_output_dir_uses_videos_subfolder(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Pin the date so a run that crosses midnight cannot change the folder.
        class _FixedDate(date):
            @classmethod
            def today(cls) -> _FixedDate:
                return cls(2026, 1, 2)

        monkeypatch.setattr("gflow_cli.paths.date", _FixedDate)
        output_root = tmp_path / "gflow-out"
        monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(output_root))
        config.reset_settings()
        manifest = _write_toml(tmp_path / "movie.toml", _VALID_MANIFEST)

        result = CliRunner().invoke(cli_main, ["movie", "run", str(manifest), "--dry-run"])

        assert result.exit_code == 0, result.output
        unwrapped = "".join(result.output.splitlines())
        assert str(output_root / "videos" / "2026-01-02") in unwrapped


def test_cli_movie_run_refuses_instruction_cards_on_migrated_host_exit_36(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1812: `gflow movie run` CLI exits 36 before scene 1 when later scene uses cards."""
    toml = tmp_path / "movie.toml"
    toml.write_text(
        'title = "T"\nproject = "proj-abc"\n'
        '[[scenes]]\nid = "s1"\naction = "plain intro"\n'
        '[[scenes]]\nid = "s2"\naction = "styled shot"\n'
        '[[scenes.instructions.card]]\ntitle = "Look"\ntext = "Warm grade."\n',
        encoding="utf-8",
    )
    client = _mock_client_cm()
    client.served_route = MagicMock(return_value="migrated")
    mock_generate = AsyncMock()
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path / "out"))
    config.reset_settings()

    with (
        patch("gflow_cli.cli_movie._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_movie._make_provider_dir", return_value=tmp_path / "prof"),
        patch("gflow_cli.services.movie_run.FlowApiClient", return_value=client),
        patch("gflow_cli.services.movie_run.OperationRecorder") as rec,
        patch("gflow_cli.services.movie_run._generate_scene", new=mock_generate),
    ):
        rec.open.return_value = MagicMock()
        result = CliRunner().invoke(cli_main, ["movie", "run", str(toml)])

    assert result.exit_code == 36, result.output
    mock_generate.assert_not_called()


class TestMovieSpeedKnobs:
    async def test_scene_cooldown_honours_module_constant(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gflow_cli.api.credit_cap import CreditBudget
        from gflow_cli.services import movie_run

        assert hasattr(movie_run, "_SCENE_COOLDOWN_S")
        monkeypatch.setattr(movie_run, "_SCENE_COOLDOWN_S", 0.0)
        sleep = AsyncMock()
        scene = Scene(id="s2", action="next")
        context = movie_run.MovieRunContext(
            _manifest(scenes=(scene,)),
            MovieState(title="T", project="p"),
            tmp_path / "state.json",
            "default",
            tmp_path,
            tmp_path,
            movie_run._BriefSyncCache(),
            CreditBudget(None),
        )
        with (
            patch("gflow_cli.services.movie_run._sync_scene_instructions", new=AsyncMock()),
            patch(
                "gflow_cli.services.movie_run._generate_scene",
                new=AsyncMock(return_value=_make_video_result()),
            ),
            patch("gflow_cli.services.movie_run.asyncio.sleep", new=sleep),
        ):
            await movie_run._run_one_scene(
                client=MagicMock(),
                recorder=MagicMock(),
                scene=scene,
                context=context,
                generated_any=True,
                run_media_ids=[],
                continue_on_error=True,
            )
        sleep.assert_awaited_once_with(0.0)

    def test_structlog_uses_plain_traceback_in_movie_tests(self) -> None:
        import structlog

        renderers = [
            p
            for p in structlog.get_config()["processors"]
            if isinstance(p, structlog.dev.ConsoleRenderer)
        ]
        assert renderers
        assert renderers[0]._exception_formatter is structlog.dev.plain_traceback  # noqa: SLF001
