"""gflow_movie_run (#1459): boundary refusals, stdout, payload, replies and checkpoints."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import structlog

from gflow_cli.api.dto import GenerationCheckpoint
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.observability import configure_logging
from gflow_cli.worker import codec
from tests.features.test_movie_run_mcp_steps import _call, _FakeClient, _manifest


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The same world the BDD steps use: an output directory and a run-wide cap."""
    from gflow_cli.config import reset_settings

    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out))
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "100")
    reset_settings()
    return {"out": out, "submits": [], "fail": set(), "fetched": [], "results": []}


def _refused(result: dict[str, Any], *words: str) -> None:
    assert result["status"] == "error", result
    assert result["error"]["next_action"] == "fix_input", result
    for word in words:
        assert word in result["error"]["detail"], result["error"]["detail"]


# --- scenario 6: run id shape, size cap ------------------------------------------------


@pytest.mark.parametrize("run_id", ["../x", "a/b", "C:x", "x" * 65, ".", "...", "NUL", "com1.x"])
def test_a_bad_run_id_is_refused(world: dict[str, Any], run_id: str) -> None:
    _refused(_call(world, manifest_toml=_manifest(), run_id=run_id, max_credits=10), "run_id")
    assert world["submits"] == []


def test_an_oversized_inline_manifest_is_refused(world: dict[str, Any]) -> None:
    big = _manifest() + "#" * (64 * 1024)
    _refused(_call(world, manifest_toml=big, run_id="big", max_credits=10), "larger than")


def test_a_movie_run_takes_a_rate_limit_token(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp import tools

    async def deny() -> bool:
        return False

    with patch.object(tools, "_run_generation_task", return_value={"status": "pending"}):
        queued = _call(world, manifest_toml=_manifest(), run_id="limited", wait=False)
    assert queued["status"] == "pending"
    stored = world["out"] / "movies" / "limited" / "movie.toml"
    assert stored.read_text(encoding="utf-8") == _manifest()

    monkeypatch.setattr(tools._rate_limiter, "acquire", deny)
    result = _call(world, manifest_toml=_manifest(("s3",)), run_id="limited", max_credits=10)
    assert result["status"] == "rate_limited"
    assert world["submits"] == []
    assert stored.read_text(encoding="utf-8") == _manifest()
    assert not list(stored.parent.glob("*.pending"))


def test_a_failed_manifest_write_leaves_no_staged_file(tmp_path: Path) -> None:
    from gflow_cli.mcp import movie_tools

    real = os.fdopen

    def full_disk(fd: int, mode: str) -> Any:
        stream = real(fd, mode)
        stream.close()
        raise OSError("No space left on device")

    with patch.object(movie_tools.os, "fdopen", full_disk), pytest.raises(OSError, match="space"):
        movie_tools._staged(tmp_path / "movie.toml", b"title = 1")
    assert list(tmp_path.iterdir()) == []


def test_invalid_visibility_preserves_the_queued_manifest(world: dict[str, Any]) -> None:
    stored = world["out"] / "movies" / "keep" / "movie.toml"
    stored.parent.mkdir(parents=True)
    stored.write_text(_manifest(), encoding="utf-8")
    result = _call(world, manifest_toml=_manifest(("s3",)), run_id="keep", browser_visibility="bad")
    _refused(result, "bad")
    assert stored.read_text(encoding="utf-8") == _manifest()


def test_a_manifest_swapped_before_enqueue_is_refused(world: dict[str, Any]) -> None:
    from gflow_cli.mcp import tools
    from gflow_cli.worker.input_integrity import input_digests

    def swap(payload: dict[str, Any]) -> dict[str, str]:
        Path(payload["manifest_path"]).write_text(_manifest(("s3",)), encoding="utf-8")
        return input_digests(payload)

    with patch.object(tools, "input_digests", swap):
        result = _call(world, manifest_toml=_manifest(), run_id="swap")

    _refused(result, "changed")
    assert world["submits"] == []


# --- scenarios 7-9: confinement ---------------------------------------------------------


def test_a_manifest_output_dir_outside_the_output_directory_is_refused(
    world: dict[str, Any], tmp_path: Path
) -> None:
    toml = 'output_dir = "../elsewhere"\n' + _manifest()
    _refused(_call(world, manifest_toml=toml, run_id="esc", max_credits=10), "output_dir")
    assert world["submits"] == []


def test_an_instruction_card_file_reference_is_refused(world: dict[str, Any]) -> None:
    toml = _manifest() + '\n[[instructions.card]]\ntitle = "Look"\ntext = "x"\nref = ["hero.png"]\n'
    with patch("gflow_cli.mcp.movie_tools.get_settings") as settings:
        settings.return_value.flow_host = "labs.google"
        settings.return_value.max_credits = 10
        result = _call(world, manifest_toml=toml, run_id="card", max_credits=10)
    _refused(result, "hero.png")


@pytest.mark.parametrize(
    "path",
    ["\\\\host\\share\\movie.toml", "//host/share/movie.toml", "\\??\\UNC\\host\\share\\m.toml"],
)
def test_a_network_path_is_refused_before_any_filesystem_call(
    world: dict[str, Any], path: str
) -> None:
    """The shared ``confine_to_output_dir`` check refuses it before building a ``Path``."""
    with patch(
        "gflow_cli.mcp.out_file.Path",
        side_effect=AssertionError("the filesystem was touched"),
    ):
        _refused(_call(world, manifest_path=path, max_credits=10), "network path")


@pytest.mark.parametrize("ref", ["secret", "notes.tiff", "Ada"])
def test_a_card_reference_that_is_not_a_media_id_is_refused(
    world: dict[str, Any], ref: str
) -> None:
    """A bare name would be resolved against the server's working directory and uploaded."""
    toml = _manifest() + _card(ref)
    with patch("gflow_cli.mcp.movie_tools.get_settings") as settings:
        settings.return_value.flow_host = "labs.google"
        settings.return_value.max_credits = 10
        result = _call(world, manifest_toml=toml, run_id="refs", max_credits=10)
    _refused(result, "media ids")


def _card(ref: str) -> str:
    return f'\n[[instructions.card]]\ntitle = "Look"\ntext = "x"\nref = ["{ref}"]\n'


def test_a_refused_inline_manifest_never_replaces_the_stored_one(world: dict[str, Any]) -> None:
    """A refused call for a run id must not change what a queued run of that id will read."""
    good = _manifest()
    _call(world, manifest_toml=good, run_id="keep", max_credits=100)
    stored = world["out"] / "movies" / "keep" / "movie.toml"
    bad = 'output_dir = "../elsewhere"\n' + good

    _refused(_call(world, manifest_toml=bad, run_id="keep", max_credits=100), "output_dir")

    assert stored.read_text(encoding="utf-8") == good
    assert not list(stored.parent.glob("*.pending"))  # the refused staging file is gone


def test_an_unreadable_state_file_refuses_without_keeping_the_staged_manifest(
    world: dict[str, Any],
) -> None:
    # The state is read before the name rule runs (#1808), so its error must clean up too.
    run = world["out"] / "movies" / "corrupt"
    run.mkdir(parents=True)
    (run / "movie-state.json").write_text("not json", encoding="utf-8")

    _refused(_call(world, manifest_toml=_manifest(), run_id="corrupt", max_credits=100), "state")

    assert not (run / "movie.toml").exists()
    assert not list(run.glob("*.pending"))


def test_the_worker_rechecks_a_manifest_changed_after_it_was_queued(world: dict[str, Any]) -> None:
    """Defence in depth: a manifest edited on disk after the tool checked it is refused when
    the worker starts, before any browser."""
    from gflow_cli.services.movie_run import mcp_refusal

    toml = _manifest() + _card("a.png")
    path = world["out"] / "m.toml"
    path.write_text(toml, encoding="utf-8")
    from gflow_cli.movie_manifest import MovieManifest

    assert "media ids" in (mcp_refusal(MovieManifest.from_toml_path(path), "labs.google") or "")


# --- scenario 11: no display -------------------------------------------------------------


def test_characters_without_a_display_are_refused_even_when_headless_is_asked(
    world: dict[str, Any],
) -> None:
    toml = _manifest() + '\n[[characters]]\nname = "Ada"\nappearance = "red coat"\n'
    with patch("gflow_cli.services.movie_run.has_display", return_value=False):
        result = _call(
            world, manifest_toml=toml, run_id="ada", max_credits=10, browser_visibility="headless"
        )
    _refused(result, "no display", "browser_visibility")


# --- scenario 19: stdout -----------------------------------------------------------------


def test_a_movie_run_writes_nothing_to_stdout(
    world: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """The whole MCP -> queue -> worker -> service path is silent on stdout, which the stdio
    transport reserves for JSON-RPC, once logging is set up as the server sets it."""
    configure_logging()
    try:
        result = _call(world, manifest_toml=_manifest(), run_id="quiet", max_credits=100)
    finally:
        structlog.reset_defaults()

    assert (result["status"], result["partial"]) == ("completed", False), result
    assert capsys.readouterr().out == ""


# --- scenarios 15, 16, 27: replies ------------------------------------------------------


def test_a_failed_run_reply_reports_every_scene(world: dict[str, Any]) -> None:
    world["fail"].add("s2")
    manifest = _manifest(("s1", "s2", "s3"))
    result = _call(world, manifest_toml=manifest, run_id="ff", max_credits=100, fail_fast=True)

    assert result["status"] == "failed", result
    by_id = {s["id"]: s["status"] for s in result["scenes"]}
    assert by_id == {"s1": "ok", "s2": "failed", "s3": "not_started"}
    assert result["completed_media_ids"] == ["m-s1"]


def test_tasks_get_reports_scene_progress_while_a_movie_runs(world: dict[str, Any]) -> None:
    from gflow_cli.movie_manifest import MovieState, SceneState
    from gflow_cli.services.movie_run import movie_progress_message

    path = world["out"] / "movies" / "live" / "movie.toml"
    path.parent.mkdir(parents=True)
    path.write_text(_manifest(), encoding="utf-8")
    state = MovieState(title="BDD", project="proj-bdd")
    state.scenes["s1"] = SceneState(
        media_id="m1", flow_operation_id=None, local_path=None, status="submitted"
    )
    state.save(MovieState.state_path_for(path))

    message = movie_progress_message({"manifest_path": str(path), "run_id": "live"})

    assert message == "Movie run: 0/2 scenes on disk; s1 billed_not_downloaded, s2 not_started"


def test_movie_payload_round_trips_through_the_codec(tmp_path: Path) -> None:
    """Scenario 27: every key the tool queues is read back by the worker unchanged."""
    payload = {
        "manifest_path": str(tmp_path / "movies" / "r1" / "movie.toml"),
        "out_dir": str(tmp_path / "movies" / "r1"),
        "max_credits": 40,
        "fail_fast": True,
        "run_id": "r1",
        "browser_visibility": "headless",
        "schema_version": codec.CURRENT_SCHEMA_VERSION,
    }

    decoded = codec.decode_payload("movie", payload)

    assert decoded.request == codec.MovieTaskRequest(
        manifest_path=Path(payload["manifest_path"]),
        out_dir=Path(payload["out_dir"]),
        max_credits=40,
        fail_fast=True,
    )
    assert codec.encode_payload("movie", decoded) == payload


@pytest.mark.parametrize("bad", [{"max_credits": -1}, {"max_credits": True}, {"out_dir": "rel"}])
def test_a_malformed_movie_payload_is_refused_before_a_browser(
    tmp_path: Path, bad: dict[str, Any]
) -> None:
    from gflow_cli.errors import QueueSchemaError

    payload = {
        "manifest_path": str(tmp_path / "movie.toml"),
        "out_dir": str(tmp_path),
        "max_credits": 10,
    } | bad

    with pytest.raises(QueueSchemaError):
        codec.decode_payload("movie", payload)


# --- scenario 16: a cancel reaches the queued run through the real submit gate -------------


def test_a_cancel_between_scenes_stops_the_run_at_the_submit_gate(world: dict[str, Any]) -> None:
    """`tasks/cancel` (abort_task) while scene 1 is done: scene 2 stops at the worker's gate
    before anything is sent, and scene 3 never starts."""
    from gflow_cli.config import get_settings
    from gflow_cli.data.store import DataStore
    from gflow_cli.worker.queue import QueueRepository, abort_task

    def cancel() -> None:
        with DataStore.open(get_settings().resolved_db_path()) as store:
            (task_id,) = store.conn.execute(
                "SELECT task_id FROM generation_queue WHERE status = 'processing'"
            ).fetchone()
            abort_task(QueueRepository(store), task_id)

    world["cancel"] = cancel
    world["cancel_before"] = {"s2"}
    result = _call(
        world, manifest_toml=_manifest(("s1", "s2", "s3")), run_id="cancel", max_credits=100
    )

    assert world["submits"] == ["s1"], result
    assert result["status"] == "failed", result
    by_id = {s["id"]: s["status"] for s in result["scenes"]}
    # s2 was attempted and stopped at the gate (nothing sent); s3 never started.
    assert by_id == {"s1": "ok", "s2": "failed", "s3": "not_started"}


def test_the_call_cap_is_the_one_each_scene_is_checked_against(world: dict[str, Any]) -> None:
    """max_credits on the call wins over GFLOW_CLI_MAX_CREDITS (100 in this world), and it
    caps the run: scene 2 may spend only what scene 1 (quoted 10) left."""
    _call(world, manifest_toml=_manifest(), run_id="cap", max_credits=40)

    assert world["caps"] == [40, 30]


# --- the run lock and the state file -------------------------------------------------------


def test_a_dead_holder_releases_the_run_lock(world: dict[str, Any]) -> None:
    """A run that crashed holding the lock never blocks a resume: the OS frees it."""
    import subprocess
    import sys

    from gflow_cli.services.movie_run import run_lock

    manifest = world["out"] / "movies" / "crash" / "movie.toml"
    holder = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "from gflow_cli.services.movie_run import run_lock\n"
        "with run_lock(Path(sys.argv[1]), 'task-crashed'):\n"
        "    os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", holder, str(manifest)], check=True, timeout=60)

    with run_lock(manifest, "task-resume"):
        pass


def test_two_manifests_in_one_folder_run_independently(world: dict[str, Any]) -> None:
    from gflow_cli.services.movie_run import run_lock

    folder = world["out"] / "films"
    with run_lock(folder / "a.toml", "task-a"), run_lock(folder / "b.toml", "task-b"):
        pass


def test_the_state_file_is_replaced_in_one_step(tmp_path: Path) -> None:
    from gflow_cli.movie_manifest import MovieState, SceneState

    path = tmp_path / "m-state.json"
    state = MovieState(title="T", project="p")
    state.scenes["s"] = SceneState(
        media_id="m", flow_operation_id=None, local_path=None, status="submitted"
    )
    state.save(path)

    assert MovieState.load(path, title="T", project="p").scenes["s"].status == "submitted"
    assert not path.with_name(path.name + ".tmp").exists()


# --- scenario 18: the queue checkpoint never goes back to "nothing spent" -----------------


def test_an_unbilled_refusal_after_a_billed_scene_keeps_the_spend_recorded() -> None:
    from gflow_cli.services.movie_run import monotonic_observer

    seen: list[GenerationCheckpoint] = []
    observe = monotonic_observer(seen.append)

    observe(GenerationCheckpoint(phase="submit_attempted"))
    observe(GenerationCheckpoint(phase="remote_started", media_ids=("m1",)))
    observe(GenerationCheckpoint(phase="submit_attempted"))
    observe(GenerationCheckpoint(phase="submit_refused"))
    observe(GenerationCheckpoint(phase="remote_started", media_ids=("m2",)))

    assert [c.phase for c in seen] == [
        "submit_attempted",
        "remote_started",
        "submit_attempted",
        "remote_started",
    ]
    assert seen[-1].media_ids == ("m1", "m2")


def test_an_unanswered_submit_then_a_refusal_keeps_the_spend_recorded() -> None:
    """Scene 1 passed the gate and timed out before Flow answered (maybe billed); scene 2 is
    refused unbilled. The row must not go back to "nothing spent"."""
    from gflow_cli.services.movie_run import monotonic_observer

    seen: list[GenerationCheckpoint] = []
    observe = monotonic_observer(seen.append)
    observe(GenerationCheckpoint(phase="submit_attempted"))
    observe(GenerationCheckpoint(phase="submit_attempted"))
    observe(GenerationCheckpoint(phase="submit_refused"))

    assert [c.phase for c in seen] == ["submit_attempted", "submit_attempted"]


def test_the_cli_refuses_a_manifest_another_run_holds(tmp_path: Path) -> None:
    from click.testing import CliRunner

    from gflow_cli.cli import main as cli_main
    from gflow_cli.services.movie_run import run_lock

    manifest = tmp_path / "movie.toml"
    manifest.write_text(_manifest(), encoding="utf-8")
    with (
        run_lock(manifest, "task-mcp"),
        patch("gflow_cli.cli_movie._resolve_profile", return_value="p"),
        patch("gflow_cli.cli_movie._make_provider_dir", return_value=tmp_path / "profile"),
    ):
        result = CliRunner().invoke(cli_main, ["movie", "run", str(manifest)])

    assert result.exit_code == 11, result.output
    assert "task-mcp" in result.output


def test_a_refusal_before_anything_billed_still_resets_the_row() -> None:
    from gflow_cli.services.movie_run import monotonic_observer

    seen: list[GenerationCheckpoint] = []
    observe = monotonic_observer(seen.append)
    observe(GenerationCheckpoint(phase="submit_attempted"))
    observe(GenerationCheckpoint(phase="submit_refused"))

    assert [c.phase for c in seen] == ["submit_attempted", "submit_refused"]


# --- the per-call browser_visibility reaches the Flow client ------------------------------


def test_browser_visibility_reaches_the_flow_client(world: dict[str, Any]) -> None:
    from gflow_cli.mcp import movie_tools
    from gflow_cli.services import movie_run

    client = MagicMock(side_effect=lambda **kw: _FakeClient(world))
    with (
        patch("gflow_cli.mcp.tools._resolve_and_validate_profile", return_value="bdd"),
        patch.object(movie_run, "FlowApiClient", client),
        patch.object(movie_run, "OperationRecorder") as recorder,
        patch("asyncio.sleep", new=AsyncMock()),
        patch.object(movie_tools, "has_display", return_value=True),  # CI runners have none
    ):
        recorder.open.return_value = MagicMock()
        import asyncio

        result = asyncio.run(
            movie_tools.gflow_movie_run(
                manifest_toml=_manifest(("s1",)),
                run_id="vis",
                max_credits=100,
                browser_visibility="headed",
            )
        )

    assert result["status"] == "completed", result
    assert client.call_args.kwargs["visibility"] is BrowserVisibility.HEADED


# --- the real recorder: the service's catalog writes beside the worker's queue writes -----


def test_a_run_with_the_real_recorder_completes(world: dict[str, Any]) -> None:
    """One scene: the recorder queries once per generation, and sharpit counts per test, so a
    second scene here would read as an N+1 that the product does not have."""
    from gflow_cli.mcp import movie_tools
    from gflow_cli.services import movie_run

    with (
        patch("gflow_cli.mcp.tools._resolve_and_validate_profile", return_value="bdd"),
        patch.object(movie_run, "FlowApiClient", return_value=_FakeClient(world)),
        patch.object(
            movie_run,
            "video_client_visibility",
            new=AsyncMock(return_value=BrowserVisibility.HEADLESS),
        ),
        patch("asyncio.sleep", new=AsyncMock()),
    ):
        import asyncio

        result = asyncio.run(
            movie_tools.gflow_movie_run(
                manifest_toml=_manifest(("s1",)), run_id="db", max_credits=100
            )
        )

    assert (result["status"], result["partial"]) == ("completed", False), result
    saved = json.loads(Path(result["state_path"]).read_text(encoding="utf-8"))
    assert {s["status"] for s in saved["scenes"].values()} == {"completed"}


@pytest.mark.parametrize("visibility", ["headed", "HEADED"])
def test_an_explicit_headed_run_without_a_display_is_refused(
    world: dict[str, Any], visibility: str
) -> None:
    """A headed browser cannot open on a server with no display: refused before queueing."""
    from gflow_cli.mcp import movie_tools

    with patch.object(movie_tools, "has_display", return_value=False):
        result = _call(
            world,
            manifest_toml=_manifest(("s1",)),
            run_id="nodisplay",
            max_credits=100,
            browser_visibility=visibility,
        )

    _refused(result, "display")
    assert world["submits"] == []
