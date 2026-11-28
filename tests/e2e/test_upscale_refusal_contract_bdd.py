"""E2E: a refused 1080p export is reported as a WAF refusal with its outcome (#1563).

Binds ``tests/features/upscale_refusal_contract.feature``. Selected by ``-m e2e_auth``;
see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why an e2e.** The offline tests feed a fake page. Only a real page proves that the
download menu's 1080p click sends ``p0UkFb``, that the page's response event carries the
reply, and that the listener reads it there.

**How.** A positive control runs first with a pass-through route on ``batchexecute``: the
export must succeed and ``p0UkFb`` must be seen, which proves the route matches what the
click sends. The second run fulfils ``p0UkFb`` in the browser with a refusal frame, so
nothing reaches Flow. Always 1080p, never 4K: the 1080p export measured 0 credits
(2026-10-07 on the menu path, 2026-11-27 on the direct path). The UI transport is pinned
so the menu path runs; a direct upscale bypasses the browser's routes.

Run with:
    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_auth \\
        tests/e2e/test_upscale_refusal_contract_bdd.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.queries import list_videos
from gflow_cli.errors import UpscaleUnavailableError, WafRejectionError, exit_code_for

scenarios("../features/upscale_refusal_contract.feature")

_EXPORT_RPC = "p0UkFb"
#: Clips tried before Flow declining 1080p for each becomes a skip (#967).
_CLIP_TRIES = 5
_STATUS = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", [mc.UNUSUAL_ACTIVITY_REASON]]]]
_REFUSAL_BODY = ")]}'\n\n1234\n" + json.dumps(
    [["wrb.fr", _EXPORT_RPC, None, None, None, _STATUS, "generic"]]
)


def _rpcid(req: Any) -> str | None:
    return mc.url_rpcid(req.url) or mc.body_rpcid(req.post_data or "")


@pytest.fixture
def world(e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)  # the user's real catalog
    reset_settings()
    rows = [
        r
        for r in list_videos(
            db_path=get_settings().resolved_db_path(), profile=profile, limit=20, offset=0
        )
        if r.project_id
    ]
    if not rows:
        pytest.skip(f"no catalogued clips for profile {profile!r}")
    return {"profile": e2e_profile_dir, "rows": rows, "tmp": tmp_path, "seen": []}


async def _export(world: dict[str, Any], row: Any, *, refuse: bool) -> Path:
    async def route(r: Any, req: Any) -> None:
        rpcid = _rpcid(req)
        world["seen"].append(rpcid)
        if refuse and rpcid == _EXPORT_RPC:
            await r.fulfill(status=200, content_type="application/json", body=_REFUSAL_BODY)
            return
        await r.continue_()

    async with FlowApiClient(profile_dir=world["profile"], transport="ui_automation") as client:
        assert client._context is not None  # noqa: SLF001
        await client._context.route("**/batchexecute*", route)  # noqa: SLF001
        out = world["tmp"] / f"{row.media_id}_{'refused' if refuse else 'control'}.mp4"
        result = await client.upsample_video(
            media_id=row.media_id, project_id=row.project_id, scale="1080p", out_path=out
        )
    return Path(str(result))


@given("a catalogued clip whose 1080p export succeeds through the download menu")
def _control(world: dict[str, Any]) -> None:
    async def run() -> None:
        refused: list[str] = []
        for row in world["rows"][:_CLIP_TRIES]:
            try:
                saved = await _export(world, row, refuse=False)
            except UpscaleUnavailableError as exc:  # Flow declines 1080p for this clip
                refused.append(f"{row.media_id}: {exc.detail}")
                continue
            assert saved.is_file(), f"control export reported {saved} but wrote nothing"
            world["row"] = row
            return
        pytest.skip(f"Flow offers no 1080p for the newest clips: {refused}")

    asyncio.run(run())
    assert _EXPORT_RPC in world["seen"], f"the 1080p click never sent {_EXPORT_RPC}"


@given("Flow's p0UkFb reply is replaced with a PUBLIC_ERROR_UNUSUAL_ACTIVITY frame")
def _armed(world: dict[str, Any]) -> None:
    world["seen"].clear()


@when("the clip is exported at 1080p through the download menu")
def _refused_run(world: dict[str, Any]) -> None:
    try:
        asyncio.run(_export(world, world["row"], refuse=True))
    except Exception as exc:  # noqa: BLE001 - the raised error is what Then checks
        world["error"] = exc


@then("gflow raises a WAF rejection with exit code 10")
def _waf(world: dict[str, Any]) -> None:
    assert _EXPORT_RPC in world["seen"], "the refused run never reached the export click"
    err = world.get("error")
    assert isinstance(err, WafRejectionError), repr(err)
    assert mc.UNUSUAL_ACTIVITY_REASON in err.detail
    assert exit_code_for(err) == 10


@then('the refusal reads charged "no" and next_action "wait"')
def _outcome(world: dict[str, Any]) -> None:
    err = world["error"]
    pd = err.to_problem_details()
    assert (pd["charged"], pd["next_action"]) == ("no", "wait"), pd
    assert "retry_after" not in pd
