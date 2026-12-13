"""Live, billed proof that `gflow_movie_run` generates a movie and resumes it (#1459).

A plain two-scene manifest (no characters, no instruction cards) runs through the real MCP
tool, queue, worker and Flow client on a profile served flow.google.com: both scenes come
back as clips on disk. The same call with the same ``run_id`` then submits nothing: every
scene is already delivered, so the run spends no credit the second time.

Spends credits: two short Omni 1.2 clips (3 s each). Opt-in: ``-m e2e_video`` with
``GFLOW_CLI_E2E_PROFILE`` and ``GFLOW_CLI_E2E_RUN_VIDEO=1``. ``GFLOW_CLI_E2E_MOVIE_MAX_CREDITS``
(default 30) caps the run; a quote above it is refused before any submit, at no cost.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from gflow_cli.config import reset_settings

from .conftest import missing_fixture

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_video]

_MANIFEST = """\
title = "gflow e2e movie"
project = "{project}"

[[scenes]]
id = "harbour"
action = "A quiet harbour at dawn, fishing boats rocking gently"
model = "omni-1.2"
duration = 3
aspect = "16:9"

[[scenes]]
id = "gulls"
action = "Gulls circling over the harbour wall in soft morning light"
model = "omni-1.2"
duration = 3
aspect = "16:9"
"""


@pytest.fixture
def out_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO") != "1":
        pytest.skip("set GFLOW_CLI_E2E_RUN_VIDEO=1 to spend credits on the movie run e2e")
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out))
    reset_settings()
    return out


async def test_a_two_scene_movie_runs_and_a_second_call_submits_nothing(
    e2e_profile_dir: Path, out_dir: Path
) -> None:
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.mcp import movie_tools

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    cap = int(os.environ.get("GFLOW_CLI_E2E_MOVIE_MAX_CREDITS", "30"))
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project:
        missing_fixture("set GFLOW_CLI_E2E_PROJECT to a Flow project id on the e2e profile")
    manifest = _MANIFEST.format(project=project)

    first = await movie_tools.gflow_movie_run(
        manifest_toml=manifest, run_id="e2e-movie", max_credits=cap, profile=profile
    )

    assert first["status"] == "completed", first
    assert first["partial"] is False, first
    scenes = {s["id"]: s for s in first["scenes"]}
    assert set(scenes) == {"harbour", "gulls"}
    for scene in scenes.values():
        assert scene["status"] == "ok", first
        body = Path(scene["path"]).read_bytes()
        assert body[4:8] == b"ftyp", f"not an MP4: {body[:8].hex()}"

    submits: list[object] = []
    original = FlowApiClient.generate_video

    async def counting(self: FlowApiClient, *args: object, **kwargs: object) -> object:
        submits.append(kwargs.get("req"))
        return await original(self, *args, **kwargs)  # type: ignore[arg-type]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(FlowApiClient, "generate_video", counting)
        second = await movie_tools.gflow_movie_run(
            manifest_toml=manifest, run_id="e2e-movie", max_credits=cap, profile=profile
        )

    assert submits == [], "the resumed call submitted a scene again"
    assert second["status"] == "completed", second
    assert {s["media_id"] for s in second["scenes"]} == {s["media_id"] for s in scenes.values()}
