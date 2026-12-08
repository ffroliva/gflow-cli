"""E2E: a refused 1080p export is reported as a WAF refusal with its outcome (#1563).

Binds ``tests/features/upscale_refusal_contract.feature``. Selected by ``-m e2e_auth``;
see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why an e2e.** The offline tests feed a fake page. Only a real page proves that the
download menu's 1080p click sends ``p0UkFb``, that the page's response event carries the
reply, and that the listener reads it there.

**How.** The positive control runs first, with a pass-through route on ``batchexecute``:
clip A's 1080p export must send ``p0UkFb`` and write the file, which proves the route
matches the RPC the click really sends. Then clip B's ``p0UkFb`` is fulfilled in the
browser with a refusal frame, so nothing reaches Flow. Two clips are needed because a
clip Flow has already rendered at 1080p sends no ``p0UkFb`` at all: Flow serves the stored
file through ``as29s`` (measured 2026-11-28), so the control leaves clip A with nothing to
refuse. Clips that Flow does not offer 1080p for, or has already rendered, are passed over.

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
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.api.transports import migrated_video_upscale as mvu
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.queries import list_videos
from gflow_cli.errors import (
    TransportTimeoutError,
    UiSelectorDriftError,
    UpscaleUnavailableError,
    WafRejectionError,
    exit_code_for,
)

scenarios("../features/upscale_refusal_contract.feature")

_EXPORT_RPC = "p0UkFb"
#: Clips tried, across both runs, before missing offers and stored renders become a skip.
_CLIP_TRIES = 40
_STATUS = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", [mc.UNUSUAL_ACTIVITY_REASON]]]]


def _refusal_body(rpcid: str) -> str:
    return ")]}'\n\n1234\n" + json.dumps([["wrb.fr", rpcid, None, None, None, _STATUS, "generic"]])


_REFUSAL_BODY = _refusal_body(_EXPORT_RPC)


#: An accepted-looking reply that starts no render, so no export ever arrives (#1571).
_EMPTY_BODY = ")]}'\n\n1234\n" + json.dumps([["wrb.fr", _EXPORT_RPC, "[]", None, None, None]])
#: The export budget while a reply is replaced: long enough for the menu, short for a test.
_STALL_BUDGET_S = 25.0


def _control_disabled(exc: Exception) -> bool:
    """A click never landed because its control was disabled: the download button (exit 23
    since #1868, the Playwright timeout as its cause) or the menu item (a raw timeout). The
    clip is passed over; any other drift or timeout is a real failure."""
    if isinstance(exc, UiSelectorDriftError):
        exc = exc.__cause__ if isinstance(exc.__cause__, Exception) else exc
    return isinstance(exc, PlaywrightTimeoutError) and "not enabled" in str(exc)


def _rpcids(req: Any) -> set[str]:
    """Every rpc a request carries: ``rpcids`` may list several, comma-separated."""
    query = parse_qs(urlsplit(req.url).query).get("rpcids", [""])[0]
    ids = {i for i in query.split(",") if i}
    body = mc.body_rpcid(req.post_data or "")
    return ids | ({body} if body else set())


@pytest.fixture
def world(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[dict[str, Any]]:
    """One browser for the whole scenario: relaunching per clip raced Chrome's own exit
    on the profile lock after a slow close (``ProcessSingleton``)."""
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)  # the user's real catalog
    reset_settings()
    db_path = get_settings().resolved_db_path()
    rows = [  # only a finished clip has an export to offer; a failed one's control is disabled
        r
        for r in list_videos(db_path=db_path, profile=profile, limit=200, offset=0)
        if r.project_id and r.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
    ]
    if not rows:
        pytest.skip(f"no catalogued clips for profile {profile!r}")
    world: dict[str, Any] = {
        "rows": rows,
        "tmp": tmp_path,
        "seen": set(),
        "used": set(),
        "fulfilled": 0,
        "refuse": None,  # the reply to inject, or None to pass every reply through
        "refuse_rpc": _EXPORT_RPC,  # the rpc whose reply is replaced
    }

    async def route(r: Any, req: Any) -> None:
        rpcids = _rpcids(req)
        world["seen"] |= rpcids
        if world["refuse"] and rpcids == {world["refuse_rpc"]}:
            await r.fulfill(status=200, content_type="application/json", body=world["refuse"])
            world["fulfilled"] += 1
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


async def _export(world: dict[str, Any], row: Any) -> Path:
    world["seen"], world["fulfilled"] = set(), 0
    out = world["tmp"] / f"{row.media_id}_{'refused' if world['refuse'] else 'control'}.mp4"
    result = await world["client"].upsample_video(
        media_id=row.media_id, project_id=row.project_id, scale="1080p", out_path=out
    )
    return Path(str(result))


async def _first(world: dict[str, Any]) -> None:
    """Export clips in turn until one sends ``p0UkFb``; record the clip and its outcome."""
    refuse = world["refuse"]
    passed: list[str] = []
    for row in world["rows"][:_CLIP_TRIES]:
        if row.media_id in world["used"]:
            continue
        world["used"].add(row.media_id)
        try:
            saved = await _export(world, row)
        except UpscaleUnavailableError as exc:  # Flow offers no 1080p for this clip
            passed.append(f"{row.media_id}: {exc.detail}")
            continue
        except (UiSelectorDriftError, PlaywrightTimeoutError) as exc:
            if not _control_disabled(exc):
                raise
            # The clip's download control stayed disabled (not hydrated); #1564 owns that.
            passed.append(f"{row.media_id}: download control disabled")
            continue
        except (WafRejectionError, TransportTimeoutError) as exc:
            if not refuse:
                raise  # a real refusal or timeout on the control run is a failure
            if isinstance(exc, TransportTimeoutError) and not world["fulfilled"]:
                # A stored render past the shortened budget: no p0UkFb was replaced.
                passed.append(f"{row.media_id}: timed out before any {_EXPORT_RPC}")
                continue
            world["error"] = exc
            return
        if _EXPORT_RPC not in world["seen"]:  # a stored render: nothing was exported
            passed.append(f"{row.media_id}: already rendered (no {_EXPORT_RPC})")
            continue
        assert not refuse, (
            f"{_EXPORT_RPC} was sent but not refused: it shared a request with another rpc "
            f"({sorted(world['seen'])}), which the route passes through"
        )
        world["control"] = saved
        return
    pytest.skip(f"no clip with an unrendered 1080p export among {len(passed)}: {passed}")


@given("a clip whose 1080p export with no interception sends p0UkFb and writes the file")
def _control(world: dict[str, Any]) -> None:
    world["loop"].run_until_complete(_first(world))
    assert world["control"].is_file(), f"control export reported {world['control']}, no file"


@when(
    "another clip's 1080p export has its p0UkFb reply replaced with a "
    "PUBLIC_ERROR_UNUSUAL_ACTIVITY frame"
)
def _refused_run(world: dict[str, Any]) -> None:
    world["refuse"] = _REFUSAL_BODY
    world["loop"].run_until_complete(_first(world))


@when("another clip's 1080p export has its p0UkFb reply replaced with an empty frame")
def _stalled_run(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mvu, "export_timeout_s", lambda _scale: _STALL_BUDGET_S)
    world["refuse"] = _EMPTY_BODY
    world["loop"].run_until_complete(_first(world))


@then("gflow raises a transport timeout")
def _timeout(world: dict[str, Any]) -> None:
    err = world["error"]
    assert world["fulfilled"] == 1, "the stall did not come from the injected p0UkFb reply"
    assert isinstance(err, TransportTimeoutError), err


@then('the timeout reads charged "no" and next_action "retry"')
def _timeout_outcome(world: dict[str, Any]) -> None:
    pd = world["error"].to_problem_details()
    assert (pd["charged"], pd["next_action"]) == ("no", "retry"), pd
    assert "spends no credits" in pd["remediation_hint"]


@given(
    "a clip Flow has already rendered at 1080p, whose export with no interception sends no "
    "p0UkFb and writes the file"
)
def _stored(world: dict[str, Any]) -> None:
    async def find() -> None:
        for row in world["rows"][:_CLIP_TRIES]:
            for _ in range(2):  # a clip rendered by its first export is stored on its second
                try:
                    saved = await _export(world, row)
                except UpscaleUnavailableError:
                    break
                except (UiSelectorDriftError, PlaywrightTimeoutError) as exc:
                    if not _control_disabled(exc):
                        raise
                    break
                if _EXPORT_RPC not in world["seen"] and saved.is_file():
                    world["stored"] = row
                    return
        pytest.skip(f"no clip offered a stored 1080p export among {_CLIP_TRIES}")

    world["loop"].run_until_complete(find())


@when(
    "the same clip's export has its as29s replies replaced with a "
    "PUBLIC_ERROR_UNUSUAL_ACTIVITY frame once the export starts"
)
def _as29s_refused(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    original = mvu.install_capture_hooks

    async def arm(page: Any, kind: str) -> None:
        await original(page, kind)
        # Page loading and hydration are past; the export starts. A page poll answered
        # after this point is refused too, so the export's own request is not singled out.
        world["refuse"] = _refusal_body("as29s")

    monkeypatch.setattr(mvu, "install_capture_hooks", arm)
    world["refuse_rpc"] = "as29s"
    with pytest.raises(WafRejectionError) as caught:
        world["loop"].run_until_complete(_export(world, world["stored"]))
    world["error"] = caught.value


@then("gflow raises a WAF rejection with exit code 10 from as29s")
def _waf_as29s(world: dict[str, Any]) -> None:
    err = world["error"]
    assert world["fulfilled"] >= 1, "the refusal did not come from an injected as29s reply"
    assert err.route == "batchexecute:as29s"
    assert exit_code_for(err) == 10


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
