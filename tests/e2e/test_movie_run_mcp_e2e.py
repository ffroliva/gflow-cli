"""Live proof, at $0, that `gflow_movie_run` resumes a run by fetching billed scenes (#1459).

The offline tests fake the Flow client. This drives the real MCP tool, queue, worker and
Flow client against a real profile: a run whose state names two already-generated,
catalogued clips with no local file must fetch both and generate nothing. The cap is 0, so
even a regression that tried to submit would be refused on Flow's quote before any submit.
The queued (`wait=false`) path is driven too, read back through the task's reply.

Opt-in: ``-m e2e_data`` with ``GFLOW_CLI_E2E_PROFILE`` set.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.composition import compose_prompt, resume_hash
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.queries import VideoRow, list_videos
from gflow_cli.movie_manifest import MovieManifest, MovieState, SceneState
from tests.e2e.test_data_download_e2e import real_catalog as real_catalog  # noqa: F401

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_data]


def _two_clips(profile: str) -> tuple[str, list[VideoRow]]:
    """Two finished clips of one project, for a two-scene state."""
    rows = list_videos(
        db_path=get_settings().resolved_db_path(), profile=profile, limit=200, offset=0
    )
    by_project: dict[str, list[VideoRow]] = {}
    for row in rows:
        if row.project_id and row.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL":
            by_project.setdefault(row.project_id, []).append(row)
    for project, clips in by_project.items():
        if len(clips) >= 2:
            return project, clips[:2]
    pytest.skip(f"no project with two catalogued clips for profile {profile!r}")


def _billed_run(out: Path, run: str, project: str, clips: list[VideoRow]) -> Path:
    """A manifest under the output directory whose state says both scenes are billed and
    neither clip is on disk."""
    path = out / "movies" / run / "movie.toml"
    path.parent.mkdir(parents=True)
    path.write_text(
        f'title = "refetch"\nproject = "{project}"\n'
        '[[scenes]]\nid = "a"\naction = "A lighthouse at dusk"\n'
        '[[scenes]]\nid = "b"\naction = "Waves against the rocks"\n',
        encoding="utf-8",
    )
    manifest = MovieManifest.from_toml_path(path)
    state = MovieState(title=manifest.title, project=manifest.project)
    for scene, clip in zip(manifest.scenes, clips, strict=True):
        prompt = compose_prompt(manifest.style, scene, manifest.characters)
        state.scenes[scene.id] = SceneState(
            media_id=clip.media_id,
            flow_operation_id=None,
            local_path=None,
            status="completed",
            prompt=prompt,
            style_hash=resume_hash(prompt),
        )
    state.save(MovieState.state_path_for(path))
    return path


@pytest.fixture
def out_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out))
    reset_settings()
    return out


def _assert_fetched(result: dict[str, Any], clips: list[VideoRow]) -> None:
    assert result["status"] == "completed", result
    assert result["partial"] is False, result
    scenes = {s["id"]: s for s in result["scenes"]}
    for sid, clip in zip(("a", "b"), clips, strict=True):
        assert scenes[sid]["status"] == "ok", result
        # The media id is the billed one: nothing was generated in its place.
        assert scenes[sid]["media_id"] == clip.media_id, result
        body = Path(scenes[sid]["path"]).read_bytes()
        assert body[4:8] == b"ftyp", f"not an MP4: {body[:8].hex()}"


async def test_movie_run_fetches_two_billed_scenes_and_generates_none(
    e2e_profile_dir: Path, real_catalog: None, out_dir: Path
) -> None:
    from gflow_cli.mcp import movie_tools

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    project, clips = _two_clips(profile)
    path = _billed_run(out_dir, "sync", project, clips)

    result = await movie_tools.gflow_movie_run(
        manifest_path=str(path.relative_to(out_dir)), max_credits=0, profile=profile
    )

    _assert_fetched(result, clips)


async def test_a_queued_movie_run_is_read_back_from_its_task(
    e2e_profile_dir: Path, real_catalog: None, out_dir: Path
) -> None:
    from gflow_cli.mcp import movie_tools
    from gflow_cli.mcp.tasks_extension import DETACHED
    from gflow_cli.mcp.tools import task_payload

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    project, clips = _two_clips(profile)
    _billed_run(out_dir, "queued", project, clips)

    handle = await movie_tools.gflow_movie_run(
        manifest_path="movies/queued/movie.toml", max_credits=0, profile=profile, wait=False
    )
    assert handle["status"] == "pending", handle
    job = DETACHED.get(handle["task_id"])  # gone already if the job has finished
    if job is not None:
        await asyncio.wait_for(job, timeout=600)

    result = task_payload(profile, handle["task_id"], get_settings().resolved_db_path())
    _assert_fetched(result, clips)


async def test_two_refusals_cost_nothing(
    e2e_profile_dir: Path, real_catalog: None, out_dir: Path
) -> None:
    """An escaping manifest path and an inline manifest without a run id are refused
    before any browser starts."""
    from gflow_cli.mcp import movie_tools

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    escape = await movie_tools.gflow_movie_run(
        manifest_path="../movie.toml", max_credits=0, profile=profile
    )
    no_run_id = await movie_tools.gflow_movie_run(
        manifest_toml='title = "t"\nproject = "p"\n', max_credits=0, profile=profile
    )

    for refused in (escape, no_run_id):
        assert refused["status"] == "error", refused
        assert refused["error"]["next_action"] == "fix_input", refused
