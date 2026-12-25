"""E2E: a refusal on the direct path's ``jwpduf`` poll ends the run at once (#1569).

Binds ``tests/features/direct_poll_refusal.feature``. Selected by ``-m e2e_auth``; see
``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why an e2e.** The offline tests feed a scripted Flow. Only a real run proves that the
direct 1080p upscale mints, sends ``p0UkFb`` and polls ``jwpduf`` through the client's own
HTTP transport, and that the poll reads a refusal frame there.

**How.** The direct path sends its requests over httpx, not through the browser, so a
pass-through httpx transport is given to the direct transport: the mint, the shell and the
``p0UkFb`` submit are real. The positive control runs first with nothing replaced: the
upscale must take the direct route and write a 1920x1080 mp4, which proves the transport
carries the run. Then the same clip is upscaled again with only the ``jwpduf`` reply
replaced by a refusal frame.

**Cost.** 1080p only: a direct 1080p upscale measured 0 credits (spike 2026-11-27, "Direct
video works end to end"). The source is a clip already in the profile's catalog, recorded
as the measured direct source (Omni 1.2 Flash, 16:9, 4 s); none is generated. Both
upscales are real ``p0UkFb`` submits, so each run leaves up to two 1080p exports of that clip
in its project.

Run with:
    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_auth -o faulthandler_timeout=0 \
        tests/e2e/test_direct_poll_refusal_bdd.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.generation_route import Route
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON
from gflow_cli.api.transports.direct_http import DirectHttpTransport
from gflow_cli.api.transports.migrated_video_upscale import mp4_track_dimensions
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.errors import WafRejectionError, exit_code_for

scenarios("../features/direct_poll_refusal.feature")

_STATUS = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", [UNUSUAL_ACTIVITY_REASON]]]]


def _refusal_body(rpcid: str) -> str:
    return ")]}'\n\n1234\n" + json.dumps([["wrb.fr", rpcid, None, None, None, _STATUS, "generic"]])


#: The measured direct upscale source, as the catalog records it.
_SOURCE_ROW = ("omni_1_2_flash", "landscape", 4.0)


class _Swap(httpx.AsyncBaseTransport):
    """Passes every request to the network, except the ``world["refuse"]`` rpc's request."""

    def __init__(self, world: dict[str, Any]) -> None:
        self._inner = httpx.AsyncHTTPTransport()
        self._world = world

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        rpcid = request.url.params.get("rpcids", "")
        self._world["sent"].append(rpcid)
        if self._world["refuse"] and rpcid == self._world["refuse"]:
            self._world["fulfilled"] += 1
            return httpx.Response(200, text=_refusal_body(rpcid))
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def _source(db_path: Path, profile: str) -> tuple[str, str]:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute(
            "SELECT flow_media_id, flow_project_id FROM assets WHERE kind = 'video' "
            "AND profile_name = ? AND model = ? AND aspect_ratio = ? AND duration_seconds = ? "
            "AND flow_workflow_id IS NOT NULL AND flow_project_id IS NOT NULL "
            "AND status IN ('ready', 'MEDIA_GENERATION_STATUS_SUCCESSFUL') "
            "ORDER BY created_at DESC LIMIT 1",
            (profile, *_SOURCE_ROW),
        ).fetchone()
    if row is None:
        pytest.skip(f"no catalogued direct-upscale source clip for profile {profile!r}")
    return str(row[0]), str(row[1])


@pytest.fixture
def world(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[dict[str, Any]]:
    """One client and one event loop for the whole scenario (a relaunch per step races
    Chrome's exit on the profile lock)."""
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)  # the user's real catalog
    reset_settings()
    media_id, project_id = _source(get_settings().resolved_db_path(), profile)
    world: dict[str, Any] = {
        "media_id": media_id,
        "project_id": project_id,
        "tmp": tmp_path,
        "sent": [],
        "fulfilled": 0,
        "refuse": None,  # the rpc whose reply is replaced with a refusal frame
    }
    loop = asyncio.new_event_loop()
    client = FlowApiClient(profile_dir=e2e_profile_dir, transport="direct_http")
    loop.run_until_complete(client.__aenter__())
    try:
        assert isinstance(client.transport, DirectHttpTransport)
        client.transport._http_transport = _Swap(world)  # noqa: SLF001
        world["client"], world["loop"] = client, loop
        yield world
    finally:
        loop.run_until_complete(client.__aexit__(None, None, None))
        loop.close()


async def _upscale(world: dict[str, Any], name: str) -> Path:
    world["sent"], world["fulfilled"] = [], 0
    result = await world["client"].upsample_video(
        media_id=world["media_id"],
        project_id=world["project_id"],
        scale="1080p",
        out_path=world["tmp"] / f"{name}.mp4",
    )
    return Path(str(result))


@given("a catalogued clip whose direct 1080p upscale with no interception writes a 1080p file")
def _control(world: dict[str, Any]) -> None:
    saved = world["loop"].run_until_complete(_upscale(world, "control"))
    assert world["client"].upscale_route is Route.DIRECT, "the upscale did not go direct"
    assert "p0UkFb" in world["sent"] and "jwpduf" in world["sent"], world["sent"]
    assert mp4_track_dimensions(saved.read_bytes()) == (1920, 1080)


def _refused(world: dict[str, Any], rpcid: str) -> None:
    world["refuse"] = rpcid
    with pytest.raises(WafRejectionError) as caught:
        world["loop"].run_until_complete(_upscale(world, "refused"))
    world["error"] = caught.value


@when("the same upscale has its jwpduf reply replaced with a PUBLIC_ERROR_UNUSUAL_ACTIVITY frame")
def _refused_poll(world: dict[str, Any]) -> None:
    _refused(world, "jwpduf")


@when("the same upscale has its as29s reply replaced with a PUBLIC_ERROR_UNUSUAL_ACTIVITY frame")
def _refused_download_read(world: dict[str, Any]) -> None:
    _refused(world, "as29s")


@then("gflow raises a WAF rejection with exit code 10 after one p0UkFb")
def _waf(world: dict[str, Any]) -> None:
    assert world["fulfilled"] == 1, "the refusal did not come from the replaced reply"
    assert world["error"].route == f"batchexecute:{world['refuse']}"
    assert world["sent"].count("p0UkFb") == 1, world["sent"]
    assert world["client"].upscale_route is Route.DIRECT
    assert exit_code_for(world["error"]) == 10


@then('the refusal reads charged "maybe" and next_action "reconcile"')
def _outcome(world: dict[str, Any]) -> None:
    pd = world["error"].to_problem_details()
    assert (pd["charged"], pd["next_action"]) == ("maybe", "reconcile"), pd
    assert world["error"].retryable is False
    assert "retry_after" not in pd
