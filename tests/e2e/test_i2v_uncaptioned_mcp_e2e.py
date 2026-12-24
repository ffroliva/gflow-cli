"""The MCP twin of the uncaptioned start frame (#2280), through the real queue and worker.

$0: ``max_credits=0`` refuses on Flow's own quote, which gflow reads after it bound the frame.
Needs ``GFLOW_CLI_E2E_PROFILE`` and ``GFLOW_CLI_E2E_UNCAPTIONED_PROJECT`` (a project of that
profile whose catalog holds a recent image without a caption). The real catalog is only copied.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.config import get_settings, reset_settings

from .test_migrated_i2v_uuid_frames_bdd import _find_images

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]


@pytest.mark.asyncio
async def test_mcp_binds_an_uncaptioned_frame_and_the_zero_cap_refuses(
    e2e_env: dict[str, str],
    e2e_profile_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project = os.environ.get("GFLOW_CLI_E2E_UNCAPTIONED_PROJECT", "").strip()
    if not project:
        pytest.skip("GFLOW_CLI_E2E_UNCAPTIONED_PROJECT must name a project with such an image")
    profile = e2e_env["GFLOW_CLI_PROFILE"]
    images = _find_images(e2e_profile_dir, profile, project, captioned=False)
    if not images:
        pytest.skip(f"Project {project} has no catalogued image without a caption (#2280)")
    frame = images[0][0]

    monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    reset_settings()
    catalog = tmp_path / "catalog.db"
    with (
        closing(sqlite3.connect(get_settings().resolved_db_path())) as real,
        closing(sqlite3.connect(catalog)) as copy,
    ):
        real.backup(copy)
        # Without a local file only the same-project rule can accept the frame.
        copy.execute(
            "DELETE FROM local_files WHERE asset_id IN"
            " (SELECT id FROM assets WHERE flow_media_id = ?)",
            (frame,),
        )
        copy.commit()
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(catalog))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", e2e_env["GFLOW_CLI_OUTPUT_DIR"])
    reset_settings()

    submits: list[Any] = []

    async def never_submit(_self: Any, _page: Any, **kwargs: Any) -> Any:
        submits.append(kwargs)
        raise AssertionError("the zero cap must refuse before the submit is clicked")

    monkeypatch.setattr(MigratedComposer, "submit_and_observe", never_submit)
    from gflow_cli.mcp.tools import gflow_generate_video

    result = await gflow_generate_video(
        prompt="slow gentle camera push",
        mode="i2v",
        initial_frame=frame,
        project=project,
        max_credits=0,
        profile=profile,
        wait=True,
    )

    assert result["error"]["exit_code"] == 45, result
    assert result["error"]["charged"] == "no", result
    assert result["error"]["quoted"] > 0, result
    assert submits == []
