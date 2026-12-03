"""Live proof that `movie run` fetches a billed scene whose clip is not on disk (#1717).

The offline tests patch ``recover_clip``, so they assert our orchestration only. This
test drives the real command against Flow: a scene state that names an already-generated
clip with no local file must come back as that clip's verified MP4, with no generation
submitted.

Spends **zero credits**: the clip is an existing catalogued video, and the run is capped
at ``--max-credits 0``, so even a regression that tried to submit would be refused on
Flow's quote before any submit.

Opt-in: ``-m e2e_data`` with ``GFLOW_CLI_E2E_PROFILE`` set.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main as cli_main
from gflow_cli.composition import compose_prompt, resume_hash
from gflow_cli.config import get_settings
from gflow_cli.data.store import DataStore
from gflow_cli.movie_manifest import MovieManifest, MovieState, SceneState
from tests.e2e.test_data_download_e2e import _catalog_video  # pyright: ignore[reportPrivateUsage]
from tests.e2e.test_data_download_e2e import real_catalog as real_catalog  # noqa: F401

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_data]


def test_rerun_fetches_a_billed_scene_without_submitting_1717(
    e2e_profile_dir: Path, real_catalog: None, tmp_path: Path
) -> None:
    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    row = _catalog_video(profile)
    toml = tmp_path / "movie.toml"
    toml.write_text(
        f'title = "refetch"\nproject = "{row.project_id}"\n'
        '[[scenes]]\nid = "billed"\naction = "A quiet harbour at dawn"\n',
        encoding="utf-8",
    )
    manifest = MovieManifest.from_toml_path(toml)
    prompt = compose_prompt(manifest.style, manifest.scenes[0], manifest.characters)
    state_path = MovieState.state_path_for(toml)
    state = MovieState(title=manifest.title, project=manifest.project)
    state.scenes["billed"] = SceneState(
        media_id=row.media_id,
        flow_operation_id=None,
        local_path=None,
        status="completed",
        prompt=prompt,
        style_hash=resume_hash(prompt),
    )
    state.save(state_path)
    out_dir = tmp_path / "out"

    result = CliRunner().invoke(
        cli_main,
        ["movie", "run", str(toml), "--profile", profile, "--out-dir", str(out_dir)]
        + ["--max-credits", "0"],
    )

    fetched = out_dir / f"{row.media_id}.mp4"
    try:
        assert result.exit_code == 0, result.output
        assert "billed, not downloaded; fetching" in result.output
        assert "Generating scene" not in result.output
        saved = json.loads(state_path.read_text(encoding="utf-8"))["scenes"]["billed"]
        assert saved["media_id"] == row.media_id
        assert saved["local_path"] == str(fetched)
        assert saved["flow_operation_id"], "no workflow id: the status record never arrived"
        body = fetched.read_bytes()
        assert body[4:8] == b"ftyp", f"not an MP4: {body[:8].hex()}"
        assert len(body) > 100_000, f"implausibly small for a clip: {len(body)} B"
    finally:
        # The run wrote a local_files row into the user's real catalog for a tmp file.
        with DataStore.open(get_settings().resolved_db_path()) as store:
            deleted = store.conn.execute(
                "DELETE FROM local_files WHERE path = ?", (str(fetched),)
            ).rowcount
            store.conn.commit()
    # The run recorded the fetched clip in the catalog, as `gflow data download` does.
    assert deleted == 1, "no local_files row was written for the fetched clip"
