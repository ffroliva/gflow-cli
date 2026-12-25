"""The MCP twin of the uncaptioned start frame (#2280), through the real queue and worker.

$0: the submit is clicked for real, but its request is aborted in the browser before it leaves.
A credit cap keeps the call on the browser route, where that abort applies.
Needs ``GFLOW_CLI_E2E_PROFILE`` and ``GFLOW_CLI_E2E_UNCAPTIONED_PROJECT`` (a project of that
profile whose catalog holds a recent image without a caption). The real catalog is only copied.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Page, Route

from gflow_cli.api.transports._mc_common import (
    BATCHEXECUTE_GLOB,
    DIRECT_COMMAND_SUBMIT_RPC,
    SUBMIT_RPCS,
    _i2v_body_problem,
    _ligature,
    body_rpcid,
    carries_rpc,
    request_body,
    url_rpcid,
)
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.errors import ConfigurationError

from .test_migrated_i2v_uuid_frames_bdd import _find_images

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]


@pytest.mark.asyncio
async def test_mcp_submits_an_uncaptioned_frame_by_its_media_id(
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
    # That composer submits on another channel, which the abort below does not cover.
    monkeypatch.setenv("GFLOW_CLI_AGENT_CENTRIC_COMPOSER", "0")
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

    problems: list[str | None] = []
    # The direct-command rpc only fetches a record here; its submit is ruled out below.
    submits = frozenset(SUBMIT_RPCS) - {DIRECT_COMMAND_SUBMIT_RPC}

    async def aborted_submit(_self: Any, page: Page, **_kwargs: Any) -> Any:
        seen = asyncio.Event()

        async def guard(route: Route) -> None:
            if not carries_rpc(route.request, submits):
                await route.continue_()
                return
            body = request_body(route.request)
            rpc = url_rpcid(route.request.url) or body_rpcid(body) or ""
            # Judged here: the raw body holds a reCAPTCHA token and must not be kept.
            problems.append(_i2v_body_problem(body, rpc, frame))
            seen.set()
            with contextlib.suppress(Exception):
                await route.abort("aborted")

        # Left in place on purpose: a late retry of the page must be aborted as well.
        await page.route(BATCHEXECUTE_GLOB, guard)
        await page.locator("button").filter(has=_ligature(page, "arrow_forward")).first.click()
        await asyncio.wait_for(seen.wait(), timeout=15)
        raise ConfigurationError(detail="submit aborted by the test")

    monkeypatch.setattr(MigratedComposer, "submit_and_observe", aborted_submit)
    from gflow_cli.mcp.tools import gflow_generate_video

    result = await gflow_generate_video(
        prompt="slow gentle camera push",
        mode="i2v",
        initial_frame=frame,
        project=project,
        max_credits=1000,
        profile=profile,
        wait=True,
    )

    assert problems == [None], result  # one submit, carrying exactly this image's media id
    assert result["error"]["exit_code"] == 11, result
