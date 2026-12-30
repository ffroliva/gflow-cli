"""Live #1929 regression for a clip with a matching workflow and an unconfirmed aspect.

Use GFLOW_CLI_E2E_PROFILE, GFLOW_CLI_E2E_PROJECT and GFLOW_CLI_E2E_UNCONFIRMED_CLIP
for a catalogued video offered 1080p but without a 1080p export. Use a fresh fixture.
Only a single, bare status-4 record with no media ID permits a menu visit. The test
stops on an annotated record, even if the service would treat it as absent. Never
automatically repeat a failed run. A held export skips before any menu action.
No 4K or direct submit. Both adapters use a disposable catalogue.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api import flow_wire
from gflow_cli.api._flow_media_edit import MediaEditSurface
from gflow_cli.api.generation_route import UNROUTABLE, upscale_aspect_slot
from gflow_cli.api.transports.batchexecute import _at, _walk_lists, parse_frames, rpc_errors
from gflow_cli.api.transports.direct_http._parse import existing_record
from gflow_cli.api.transports.direct_http._transport import DirectHttpTransport
from gflow_cli.api.transports.direct_http._upscale import listed_source_row
from gflow_cli.cli import main
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.store import DataStore
from gflow_cli.mcp import tools
from gflow_cli.services.catalog_sync import parse_project_contents
from tests.e2e.test_direct_upscale_scales_e2e import _balance, _check_output, _seed

if TYPE_CHECKING:
    from tests.e2e._redacted_env import RedactedEnv

scenarios("../features/unconfirmed_upscale.feature")


def _export_state(reply: str, derived: str) -> str:
    frames = [f for name, f in parse_frames(reply) if name == "jwpduf"]
    if len(frames) != 1 or rpc_errors(reply):
        return "unknown"
    matches = [r for r in _walk_lists(frames[0]) if _at(r, 0) == derived]
    if len(matches) != 1:
        return "unknown"
    row = matches[0]
    status = _at(row, 5, 8)
    if type(_at(status, 0)) is int and status[0] == 4 and row[2] is None:
        if status == [4]:
            return "stub"
        # The live reply can carry detail without an error code. Keep the guard closed.
        return "annotated"
    record = existing_record(reply, "jwpduf", derived)
    if record and record.is_running:
        return "running"
    return "held" if record and record.is_done else "unknown"


def _guard(monkeypatch: pytest.MonkeyPatch, project: str, media: str, workflow: str) -> list[str]:
    read = flow_wire.read_text
    menu = MediaEditSurface._upscale_via_menu
    events: list[str] = []
    derived = f"{workflow}_upsampled"

    async def observe(profile: Path, rpcid: str, payload: list[Any]) -> str:
        reply = await read(profile, rpcid, payload)
        if (
            rpcid == "Zzl0ze"
            and payload == [f"projects/{project}", None, None, None, [1]]
            and not rpc_errors(reply)
        ):
            [frame] = [f for name, f in parse_frames(reply) if name == rpcid]
            listing = parse_project_contents(frame)
            if listing.complete and media in listing.present and media not in listing.archived:
                row = listed_source_row(frame, media)
                if row == {"workflow_id": workflow, "source": UNROUTABLE}:
                    events.append("listing")
        if rpcid == "jwpduf" and payload == [None, None, [[derived]]]:
            events.append(_export_state(reply, derived))
        return reply

    async def once(client: Any, pid: str, mid: str, scale: str) -> bytes:
        if (pid, mid, scale) != (project, media, "1080p") or events != ["listing", "stub"]:
            events.append("menu-blocked")
            pytest.fail("Refusing a menu export without a matching listing and a fresh stub")
        events.append("menu")
        return await menu(client, pid, mid, scale)

    async def forbidden(*_args: Any, **_kwargs: Any) -> None:
        events.append("direct-blocked")
        pytest.fail("This clip must never send an aspect over direct HTTP")

    monkeypatch.setattr(flow_wire, "read_text", observe)
    monkeypatch.setattr(MediaEditSurface, "_upscale_via_menu", once)
    monkeypatch.setattr(DirectHttpTransport, "upscale_video_direct", forbidden)
    return events


@given(
    "a catalogued test clip whose current listing cannot supply the export aspect",
    target_fixture="clip",
)
def _clip(
    e2e_profile_dir: Path, e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    del e2e_profile_dir  # use the signed-in home for the read only
    media = os.environ.get("GFLOW_CLI_E2E_UNCONFIRMED_CLIP", "").strip()
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not media or not project:
        pytest.skip("needs a dedicated unconfirmed clip and its project")
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    reset_settings()
    profile = e2e_env["GFLOW_CLI_PROFILE"]
    with DataStore.open_readonly(get_settings().resolved_db_path()) as db:
        row = db.conn.execute(
            """SELECT flow_media_id, flow_project_id, flow_workflow_id, model, aspect_ratio,
                      duration_seconds FROM assets WHERE kind='video' AND profile_name=?
               AND flow_project_id=? AND flow_media_id=? AND out_of_sync_at IS NULL""",
            (profile, project, media),
        ).fetchone()
    assert row and row[2] and upscale_aspect_slot(dict(row)) is not None
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR"):
        monkeypatch.setenv(key, e2e_env[key])
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "direct_http")
    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "flow.google.com")
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "0")
    reset_settings()
    if flow_wire.proxy_configured():
        pytest.skip("this scenario requires direct reads")
    _seed(e2e_env, tuple(row))
    return {
        "profile": profile,
        "project": project,
        "media_id": media,
        "before": _balance(e2e_env),
        "events": _guard(monkeypatch, project, media, row[2]),
    }


@when("the CLI requests a new 1080p export", target_fixture="export")
def _request(clip: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    result = CliRunner().invoke(
        main,
        [
            "video",
            "upscale",
            clip["media_id"],
            "--scale",
            "1080p",
            "--json",
            "--profile",
            clip["profile"],
            "--project",
            clip["project"],
            "--out",
            str(tmp_path / "cli"),
        ],
    )
    if result.exit_code:
        # The CLI maps guard exceptions to exit 1. Only log our own stage names.
        pytest.fail(f"CLI exited {result.exit_code} after {clip['events']}")
    return json.loads(result.stdout)


@then("the menu delivers a 1080p video without a direct submission")
def _menu(clip: dict[str, Any], export: dict[str, Any]) -> None:
    if clip["events"] == ["listing", "held"] and export["route"] == "direct":
        pytest.skip("Flow already holds the export")
    assert clip["events"] == ["listing", "stub", "menu"]
    assert (export["route"], export["scale"]) == ("ui", "1080p")
    _check_output(Path(export["path"]), 1080)


@then("MCP reads the held export without a second menu visit or a credit change")
def _held(clip: dict[str, Any], e2e_env: RedactedEnv) -> None:
    result = asyncio.run(
        tools.gflow_upscale_video(
            media_id=clip["media_id"],
            project=clip["project"],
            profile=clip["profile"],
            scale="1080p",
        )
    )
    assert result["status"] == "ok", clip["events"]
    events = clip["events"]
    assert events[:4] == ["listing", "stub", "menu", "listing"]
    assert all(state == "running" for state in events[4:-1])
    assert events[-1] == "held"
    assert (result["route"], result["visibility"], result["scale"]) == ("direct", None, "1080p")
    _check_output(Path(result["path"]), 1080)
    assert _balance(e2e_env) == clip["before"]
