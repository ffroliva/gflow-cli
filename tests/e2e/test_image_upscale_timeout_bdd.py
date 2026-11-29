"""E2E: a 2K image upscale that receives no image times out as a free retry (#1571).

Binds ``tests/features/image_upscale_timeout.feature``. Selected by ``-m e2e_auth``; see
``docs/E2E_TESTING.md`` § BDD-bound e2e.

**How.** The positive control runs first with nothing replaced: the newest catalogued image
is upscaled to 2K and the file is written, which proves the route matches the ``SPrCad``
request the menu click sends. Then the same image is upscaled again with only its
``SPrCad`` reply replaced by an empty frame, so no image and no blob arrive, and the
upscale's own 90 s budget runs out.

**Cost.** 0 credits: a 2K image upscale is free (``tests/e2e/test_migrated_upscale_e2e.py``).

Run with:
    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_auth -o faulthandler_timeout=0 \
        tests/e2e/test_image_upscale_timeout_bdd.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.queries import list_images
from gflow_cli.errors import TransportTimeoutError

scenarios("../features/image_upscale_timeout.feature")

_RPC = "SPrCad"
_EMPTY_BODY = ")]}'\n\n1234\n" + json.dumps([["wrb.fr", _RPC, "[]", None, None, None]])


@pytest.fixture
def world(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[dict[str, Any]]:
    """One browser for the whole scenario (a relaunch per step races Chrome's exit)."""
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)  # the user's real catalog
    reset_settings()
    rows = list_images(
        db_path=get_settings().resolved_db_path(), profile=profile, limit=20, offset=0
    )
    usable = [r for r in rows if r.project_id]
    if not usable:
        pytest.skip(f"no catalogued images for profile {profile!r}")
    world: dict[str, Any] = {"row": usable[0], "tmp": tmp_path, "stall": False, "fulfilled": 0}

    async def route(r: Any, req: Any) -> None:
        rpcids = parse_qs(urlsplit(req.url).query).get("rpcids", [""])[0].split(",")
        if world["stall"] and rpcids == [_RPC]:
            world["fulfilled"] += 1
            await r.fulfill(status=200, content_type="application/json", body=_EMPTY_BODY)
            return
        await r.continue_()

    loop = asyncio.new_event_loop()
    client = FlowApiClient(profile_dir=e2e_profile_dir, transport="ui_automation")
    loop.run_until_complete(client.__aenter__())
    try:
        assert client._context is not None  # noqa: SLF001
        loop.run_until_complete(client._context.route("**/batchexecute*", route))  # noqa: SLF001
        world["client"], world["loop"] = client, loop
        yield world
    finally:
        loop.run_until_complete(client.__aexit__(None, None, None))
        loop.close()


async def _upscale(world: dict[str, Any], name: str) -> Path:
    row = world["row"]
    result = await world["client"].upsample_image(
        media_id=row.media_id,
        project_id=row.project_id,
        target_resolution=TargetResolution.RES_2K,
        out_path=world["tmp"] / f"{row.media_id}_{name}.jpg",
    )
    return Path(str(result))


@given("a catalogued image whose 2K upscale with no interception writes the file")
def _control(world: dict[str, Any]) -> None:
    saved = world["loop"].run_until_complete(_upscale(world, "control"))
    assert saved.is_file() and saved.stat().st_size > 0, saved


@when("the same 2K upscale has its SPrCad reply replaced with an empty frame")
def _stalled(world: dict[str, Any]) -> None:
    world["stall"] = True
    with pytest.raises(TransportTimeoutError) as caught:
        world["loop"].run_until_complete(_upscale(world, "stalled"))
    world["error"] = caught.value


@then("gflow raises a transport timeout after one SPrCad")
def _timeout(world: dict[str, Any]) -> None:
    assert world["fulfilled"] == 1, "the timeout did not follow the replaced SPrCad reply"


@then('the image timeout reads charged "no" and next_action "retry"')
def _outcome(world: dict[str, Any]) -> None:
    pd = world["error"].to_problem_details()
    assert (pd["charged"], pd["next_action"]) == ("no", "retry"), pd
    assert "spends no credits" in pd["remediation_hint"]
