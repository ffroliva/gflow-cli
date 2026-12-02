"""Step bindings for movie_run_mcp.feature (#1459).

The MCP tool is called in-process with the run loop's Flow client replaced by a fake that
records every submit, so "no generation is submitted" is an observation, not an inference.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.api.dto import GenerationCheckpoint
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports.migrated_recover import RecoveredClip
from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus
from gflow_cli.composition import compose_prompt, resume_hash
from gflow_cli.config import reset_settings
from gflow_cli.errors import UiSelectorDriftError
from gflow_cli.movie_manifest import MovieManifest, MovieState, SceneState

scenarios("movie_run_mcp.feature")

_SCENES = {
    "s1": "A lighthouse at dusk",
    "s2": "Waves against the rocks",
    "s3": "Gulls over the bay",
}


def _manifest(scene_ids: tuple[str, ...] = ("s1", "s2"), *, card: bool = False) -> str:
    text = 'title = "BDD"\nproject = "proj-bdd"\n'
    if card:
        text += '[[instructions.card]]\ntitle = "Look"\ntext = "Warm grade."\n'
    for sid in scene_ids:
        text += f'\n[[scenes]]\nid = "{sid}"\naction = "{_SCENES[sid]}"\n'
    return text


class _FakeClient:
    """Flow client double: records submits; a scene listed in ``fail`` raises."""

    def __init__(self, world: dict[str, Any]) -> None:
        self.world = world
        self.page = MagicMock()

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def generate_video(
        self,
        *,
        req: Any,
        out_dir: Path,
        on_checkpoint: Any = None,
        on_started: Any = None,
        **kwargs: Any,
    ) -> VideoResult:
        sid = next(s for s, action in _SCENES.items() if action in req.prompt)
        if sid in self.world.get("cancel_before", set()):
            self.world["cancel"]()
        if on_checkpoint is not None:  # the queue's submit gate, as the transport calls it
            on_checkpoint(GenerationCheckpoint(phase="submit_attempted"))
        self.world["submits"].append(sid)
        self.world.setdefault("caps", []).append(req.max_credits)
        if sid in self.world["fail"]:
            raise UiSelectorDriftError(detail=f"{sid} drift", charged="no")
        if on_started is not None:
            on_started(VideoStarted(media_id=f"m-{sid}"))
        path = out_dir / f"m-{sid}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"clip")
        return VideoResult(
            status=VideoStatus(media_id=f"m-{sid}", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
            local_path=path,
            flow_operation_id=f"op-{sid}",
            quoted_credits=10,
        )


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out))
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "100")
    reset_settings()
    return {"out": out, "submits": [], "fail": set(), "fetched": [], "results": []}


def _call(world: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    from gflow_cli.mcp import movie_tools
    from gflow_cli.services import movie_run

    async def recover(page: object, **kw: Any) -> RecoveredClip:
        world["fetched"].append(kw["media_id"])
        path = Path(kw["out_dir"]) / f"{kw['media_id']}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"clip")
        return RecoveredClip(media_id=kw["media_id"], workflow_id="wf", path=path, bytes=4)

    reset_settings()
    with (
        patch("gflow_cli.mcp.tools._resolve_and_validate_profile", return_value="bdd"),
        patch.object(movie_run, "FlowApiClient", return_value=_FakeClient(world)),
        patch.object(movie_run, "OperationRecorder") as recorder,
        patch.object(
            movie_run,
            "video_client_visibility",
            new=AsyncMock(return_value=BrowserVisibility.HEADLESS),
        ),
        patch.object(movie_run, "ui_surface_visibility", return_value=BrowserVisibility.HEADLESS),
        patch.object(movie_run, "recover_clip", new=AsyncMock(side_effect=recover)),
        patch("asyncio.sleep", new=AsyncMock()),
    ):
        recorder.open.return_value = MagicMock()
        result = asyncio.run(movie_tools.gflow_movie_run(**kwargs))
    world["results"].append(result)
    return result


# --- Given -------------------------------------------------------------------------------


@given(
    parsers.parse(
        'a movie state where scene "{sid}" is completed with media id "{media_id}" '
        "and no local file"
    )
)
def given_billed_scene(world: dict[str, Any], sid: str, media_id: str) -> None:
    path = world["out"] / "film" / "movie.toml"
    path.parent.mkdir(parents=True)
    path.write_text(_manifest(), encoding="utf-8")
    manifest = MovieManifest.from_toml_path(path)
    state = MovieState(title=manifest.title, project=manifest.project)
    for scene in manifest.scenes:
        prompt = compose_prompt(manifest.style, scene, manifest.characters)
        on_disk = world["out"] / f"m-{scene.id}.mp4"
        if scene.id != sid:
            on_disk.write_bytes(b"clip")
        state.scenes[scene.id] = SceneState(
            media_id=media_id if scene.id == sid else f"m-{scene.id}",
            flow_operation_id=None,
            local_path=None if scene.id == sid else str(on_disk),
            status="completed",
            prompt=prompt,
            style_hash=resume_hash(prompt),
        )
    state.save(MovieState.state_path_for(path))
    world["manifest_path"] = "film/movie.toml"
    world["billed"] = media_id


@given("the account is served flow.google.com")
def given_flow_google_com(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "flow.google.com")


@given(parsers.parse('run id "{run_id}" is held by a running task'))
def given_run_held(world: dict[str, Any], run_id: str, request: pytest.FixtureRequest) -> None:
    from gflow_cli.services.movie_run import run_lock

    held = run_lock(world["out"] / "movies" / run_id / "movie.toml", "task-running")
    held.__enter__()
    request.addfinalizer(lambda: held.__exit__(None, None, None))


@given("no GFLOW_CLI_MAX_CREDITS is configured")
def given_no_cap(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    # Requests `world` first: that fixture sets a cap, which this step then removes.
    monkeypatch.delenv("GFLOW_CLI_MAX_CREDITS", raising=False)


@given("the second scene's generation fails")
def given_second_fails(world: dict[str, Any]) -> None:
    world["fail"].add("s2")


@given("a three-scene manifest whose second scene's generation fails")
def given_three_scenes(world: dict[str, Any]) -> None:
    world["scene_ids"] = ("s1", "s2", "s3")
    world["fail"].add("s2")


# --- When --------------------------------------------------------------------------------


@when("gflow_movie_run is called with the manifest path")
def when_manifest_path(world: dict[str, Any]) -> None:
    _call(world, manifest_path=world["manifest_path"], max_credits=100)


@when("gflow_movie_run is called with an inline manifest and no run id")
def when_inline_no_run_id(world: dict[str, Any]) -> None:
    _call(world, manifest_toml=_manifest(), max_credits=100)


@when(parsers.parse('gflow_movie_run is called with manifest path "{path}"'))
def when_bad_path(world: dict[str, Any], path: str) -> None:
    _call(world, manifest_path=path, max_credits=100)


@when("gflow_movie_run is called with an inline manifest that has an instruction card")
def when_card(world: dict[str, Any]) -> None:
    _call(world, manifest_toml=_manifest(card=True), run_id="cards", max_credits=100)


@when(parsers.parse('gflow_movie_run is called with an inline manifest and run id "{run_id}"'))
def when_inline(world: dict[str, Any], run_id: str) -> None:
    _call(world, manifest_toml=_manifest(), run_id=run_id, max_credits=100)


@when(
    parsers.parse(
        'gflow_movie_run is called again with the same inline manifest and run id "{run_id}"'
    )
)
def when_inline_again(world: dict[str, Any], run_id: str) -> None:
    _call(world, manifest_toml=_manifest(), run_id=run_id, max_credits=100)


@when(
    parsers.parse(
        'gflow_movie_run is called with an inline manifest, run id "{run_id}" and no max_credits'
    )
)
def when_no_cap(world: dict[str, Any], run_id: str) -> None:
    _call(world, manifest_toml=_manifest(), run_id=run_id)


@when(parsers.parse('gflow_movie_run is called with fail_fast true and run id "{run_id}"'))
def when_fail_fast(world: dict[str, Any], run_id: str) -> None:
    manifest = _manifest(world.get("scene_ids", ("s1", "s2")))
    _call(world, manifest_toml=manifest, run_id=run_id, max_credits=100, fail_fast=True)


# --- Then --------------------------------------------------------------------------------


@then(parsers.parse('the clip for "{media_id}" is downloaded'))
def then_downloaded(world: dict[str, Any], media_id: str) -> None:
    assert world["fetched"] == [media_id]


@then("no generation is submitted")
def then_no_submit(world: dict[str, Any]) -> None:
    assert world["submits"] == []


@then(parsers.parse('the result status is "{status}"'))
def then_status(world: dict[str, Any], status: str) -> None:
    _assert_run(world["results"][-1], status)


def _assert_run(result: dict[str, Any], status: str) -> None:
    """A run's outcome on the wire: `completed` (so tasks/get is not isError) + `partial`."""
    assert result["status"] == "completed", result
    assert result["partial"] is (status == "partial"), result


@then(parsers.parse('the second result status is "{status}"'))
def then_second_status(world: dict[str, Any], status: str) -> None:
    _assert_run(world["results"][1], status)


@then("the call fails with a fix_input problem")
def then_fix_input(world: dict[str, Any]) -> None:
    result = world["results"][-1]
    assert result["status"] == "error", result
    assert result["error"]["next_action"] == "fix_input", result


@then("the problem says gflow cannot drive instruction cards on flow.google.com yet")
def then_cards_message(world: dict[str, Any]) -> None:
    detail = world["results"][-1]["error"]["detail"]
    assert "instruction cards" in detail and "flow.google.com" in detail, detail


@then("the problem names the running task")
def then_names_task(world: dict[str, Any]) -> None:
    assert "task-running" in world["results"][-1]["error"]["detail"]


@then(parsers.parse("{count:d} generations were submitted in total"))
def then_total_submits(world: dict[str, Any], count: int) -> None:
    assert len(world["submits"]) == count, world["submits"]


@then(parsers.parse('scene "{sid}" reports status "{status}" with a downloaded clip'))
def then_scene_ok(world: dict[str, Any], sid: str, status: str) -> None:
    scene = next(s for s in world["results"][-1]["scenes"] if s["id"] == sid)
    assert scene["status"] == status and scene["downloaded"] is True, scene


@then(parsers.parse('scene "{sid}" reports status "{status}"'))
def then_scene_status(world: dict[str, Any], sid: str, status: str) -> None:
    scene = next(s for s in world["results"][-1]["scenes"] if s["id"] == sid)
    assert scene["status"] == status, scene


@then(parsers.parse('the call fails and reports completed media ids for scene "{sid}"'))
def then_fail_fast_ids(world: dict[str, Any], sid: str) -> None:
    result = world["results"][-1]
    assert result["status"] in ("failed", "error"), result
    assert f"m-{sid}" in result["error"].get("completed_media_ids", []), result


@then(parsers.parse('scene "{sid}" was never submitted'))
def then_never_submitted(world: dict[str, Any], sid: str) -> None:
    assert sid not in world["submits"]
