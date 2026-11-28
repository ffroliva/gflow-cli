"""E2E: a refused 1080p export is reported as a WAF refusal with its outcome (#1563).

Binds ``tests/features/upscale_refusal_contract.feature``. Selected by ``-m e2e_auth``;
see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why an e2e.** The offline tests feed a fake page. Only a real page proves that the
download menu's 1080p click sends ``p0UkFb``, that the page's response event carries the
reply, and that the listener reads it there.

**How.** ``p0UkFb`` is fulfilled in the browser with a refusal frame, so nothing reaches
Flow. A clip Flow has already rendered at 1080p sends no ``p0UkFb`` at all: Flow serves
the stored file through ``as29s`` (measured 2026-11-28). So the refused run comes first,
on a clip whose export is not rendered yet, and the positive control follows on the same
clip with no interception: it must send ``p0UkFb`` and write the file, which proves the
route matched the RPC the click really sends. A control run first would render the clip
and leave nothing to refuse.

**Cost.** Always 1080p, never 4K: the 1080p export measured 0 credits (2026-10-07 on the
menu path, 2026-11-27 on the direct path). The UI transport is pinned so the menu path
runs; a direct upscale bypasses the browser's routes.

Run with (the run lasts 2-3 minutes; on Windows the 60 s ``faulthandler_timeout`` stack
dump can crash the process mid-run, so it is turned off here):
    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_auth -o faulthandler_timeout=0 \
        tests/e2e/test_upscale_refusal_contract_bdd.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.queries import list_videos
from gflow_cli.errors import UpscaleUnavailableError, WafRejectionError, exit_code_for

scenarios("../features/upscale_refusal_contract.feature")

_EXPORT_RPC = "p0UkFb"
#: Clips tried before a missing 1080p offer or an already-rendered export becomes a skip.
_CLIP_TRIES = 10
_STATUS = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", [mc.UNUSUAL_ACTIVITY_REASON]]]]
_REFUSAL_BODY = ")]}'\n\n1234\n" + json.dumps(
    [["wrb.fr", _EXPORT_RPC, None, None, None, _STATUS, "generic"]]
)


def _rpcids(req: Any) -> set[str]:
    """Every rpc a request carries: ``rpcids`` may list several, comma-separated."""
    query = parse_qs(urlsplit(req.url).query).get("rpcids", [""])[0]
    ids = {i for i in query.split(",") if i}
    body = mc.body_rpcid(req.post_data or "")
    return ids | ({body} if body else set())


@pytest.fixture
def world(e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)  # the user's real catalog
    reset_settings()
    db_path = get_settings().resolved_db_path()
    rows = [
        r
        for r in list_videos(db_path=db_path, profile=profile, limit=200, offset=0)
        if r.project_id
    ]
    if not rows:
        pytest.skip(f"no catalogued clips for profile {profile!r}")
    return {
        "profile": e2e_profile_dir,
        "rows": rows,
        "tmp": tmp_path,
        "seen": set(),
        "fulfilled": 0,
    }


async def _export(world: dict[str, Any], row: Any, *, refuse: bool) -> Path:
    world["seen"], world["fulfilled"] = set(), 0

    async def route(r: Any, req: Any) -> None:
        rpcids = _rpcids(req)
        world["seen"] |= rpcids
        if refuse and rpcids == {_EXPORT_RPC}:
            await r.fulfill(status=200, content_type="application/json", body=_REFUSAL_BODY)
            world["fulfilled"] += 1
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


@given("a catalogued clip whose 1080p export Flow has not rendered yet")
def _candidates(world: dict[str, Any]) -> None:
    """Nothing is sent here; the When step tries clips until one sends ``p0UkFb``."""


@when("its 1080p export's p0UkFb reply is replaced with a PUBLIC_ERROR_UNUSUAL_ACTIVITY frame")
def _refused_run(world: dict[str, Any]) -> None:
    async def run() -> None:
        passed: list[str] = []
        for row in world["rows"][:_CLIP_TRIES]:
            try:
                await _export(world, row, refuse=True)
            except UpscaleUnavailableError as exc:  # Flow offers no 1080p for this clip
                passed.append(f"{row.media_id}: {exc.detail}")
                continue
            except WafRejectionError as exc:
                world["row"], world["error"] = row, exc
                return
            # The export completed with p0UkFb intercepted: Flow served a stored render.
            assert _EXPORT_RPC not in world["seen"], (
                f"{_EXPORT_RPC} was sent but not refused: it shared a request with another "
                f"rpc ({sorted(world['seen'])}), which the route passes through"
            )
            passed.append(f"{row.media_id}: already rendered (no {_EXPORT_RPC})")
        pytest.skip(f"no clip with an unrendered 1080p export among {len(passed)}: {passed}")

    asyncio.run(run())


@then("gflow raises a WAF rejection with exit code 10")
def _waf(world: dict[str, Any]) -> None:
    err = world["error"]
    assert world["fulfilled"] == 1, "the refusal did not come from the injected p0UkFb reply"
    assert mc.UNUSUAL_ACTIVITY_REASON in err.detail
    assert exit_code_for(err) == 10


@then('the refusal reads charged "no" and next_action "wait"')
def _outcome(world: dict[str, Any]) -> None:
    pd = world["error"].to_problem_details()
    assert (pd["charged"], pd["next_action"]) == ("no", "wait"), pd
    assert "retry_after" not in pd


@then("the same export with no interception sends p0UkFb and writes the file")
def _control(world: dict[str, Any]) -> None:
    saved = asyncio.run(_export(world, world["row"], refuse=False))
    assert _EXPORT_RPC in world["seen"], (
        f"the export sent {sorted(world['seen'])}, not {_EXPORT_RPC}"
    )
    assert saved.is_file(), f"control export reported {saved} but wrote nothing"
