"""E2E: generating without a project on an account Flow serves from flow.google.com (#864).

labs.google's ``project.createProject`` answers 404 "Flow RPCs have been deprecated and
disabled" (or 401 for a session without a labs token), so every no-project path now
creates the project on flow.google.com. Each surface the change touches is driven here,
and each MCP twin separately — they share a service, not an adapter::

    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e tests/e2e/test_project_create_e2e.py -v

Cost: $0 in credits. ``e2e_auth`` tests create empty projects (free) and, for video,
intercept the submit with ``route.abort()`` so Flow never sees it. ``e2e_image`` tests use
Flow's daily image quota. Every created project is titled ``gflow-e2e-864-*``; there is no
delete route, so remove them in Flow when convenient.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
import structlog
from click.testing import CliRunner

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.submit_policy import not_sent
from gflow_cli.api.transports import migrated_composer
from gflow_cli.api.transports.direct_http import DirectHttpTransport
from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode
from gflow_cli.cli import main
from gflow_cli.config import Settings, reset_settings
from gflow_cli.errors import (
    BrowserSessionClosedError,
    InsufficientCreditsError,
    TransportTimeoutError,
)
from gflow_cli.json_output import error_payload
from gflow_cli.mcp import image_tools
from gflow_cli.mcp import tools as mcp_tools
from tests.e2e._home_tab import show_home_walkthrough, show_quick_flows_tab

pytestmark = pytest.mark.e2e

_UUID = migrated_composer.UUID_RE


def _gflow(env: dict[str, str], *args: str) -> dict[str, Any]:
    proc = subprocess.run(  # noqa: S603 - fixed argv, our own CLI
        [sys.executable, "-m", "gflow_cli.cli", *args, "--json"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=600,
        check=False,
    )
    assert proc.returncode == 0, (
        f"exit {proc.returncode}\n{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}"
    )
    # `--json` pretty-prints one document; anything logged before it is not JSON.
    out = proc.stdout
    return json.loads(out[out.index("{") :])


def _title(kind: str) -> str:
    return f"gflow-e2e-864-{kind}-{uuid.uuid4().hex[:6]}"


@pytest.fixture
def auto_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
    reset_settings()


async def _read_title(profile_dir: Path, project_id: str) -> str:
    async with FlowApiClient(profile_dir=profile_dir) as client:
        page = client._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        await page.goto(
            migrated_composer.MIGRATED_PROJECT_URL.format(project_id=project_id),
            wait_until="domcontentloaded",
        )
        field = page.locator(migrated_composer.PROJECT_TITLE_INPUT).first
        await field.wait_for(state="visible", timeout=45_000)
        return await field.input_value()


# --- project create / rename --------------------------------------------------------------


@pytest.mark.e2e_auth
async def test_cli_project_create_and_rename_land_on_flow(
    e2e_env: dict[str, str], e2e_profile_dir: Path, auto_host: None
) -> None:
    """The commands users run, then Flow's own header as the witness."""
    created = _gflow(e2e_env, "project", "create", "--name", _title("create"))
    project_id = created["project_id"]
    assert _UUID.fullmatch(project_id), created

    renamed = _title("renamed")
    _gflow(e2e_env, "project", "rename", project_id, renamed)

    assert await _read_title(e2e_profile_dir, project_id) == renamed


@pytest.mark.e2e_auth
async def test_cli_project_create_from_the_quick_flows_tab(
    e2e_env: dict[str, str], e2e_profile_dir: Path, auto_host: None
) -> None:
    """The home opens on its quick-flows tab, which renders no projects grid: Create must
    select the projects tab itself (the canary's exit 23 of 2026-12-15)."""
    await show_quick_flows_tab(e2e_profile_dir)

    created = _gflow(e2e_env, "project", "create", "--name", _title("quick-flows"))

    assert _UUID.fullmatch(created["project_id"]), created


@pytest.mark.e2e_auth
async def test_cli_project_create_with_the_home_walkthrough_up(
    e2e_env: dict[str, str], e2e_profile_dir: Path, auto_host: None
) -> None:
    """Flow's home walkthrough (2026-12-16) opens a few seconds after load until it is ended,
    switches the home to the quick-flows tab and shields the Projects tab: Create must still
    reach the New project button."""
    await show_home_walkthrough(e2e_profile_dir)

    created = _gflow(e2e_env, "project", "create", "--name", _title("walkthrough"))

    assert _UUID.fullmatch(created["project_id"]), created


@pytest.mark.e2e_auth
async def test_create_project_browser_closes_before_click(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Close this test's live page on the project landing, before any create click."""
    wait_anchor = migrated_composer._wait_anchor

    async def close_at_anchor(page: Any, selector: str, **kwargs: Any) -> Any:
        await page.close()
        return await wait_anchor(page, selector, **kwargs)

    monkeypatch.setattr(migrated_composer, "_wait_anchor", close_at_anchor)
    settings = Settings(flow_host="flow.google.com", incident_capture=False)
    async with FlowApiClient(
        profile_dir=e2e_profile_dir, settings=settings, transport="ui_automation"
    ) as client:
        with pytest.raises(BrowserSessionClosedError) as caught:
            await client.create_project(title="unused")

    error = error_payload(caught.value)["error"]
    assert (error["exit_code"], error["charged"], error["next_action"], error["retryable"]) == (
        15,
        "no",
        "retry",
        True,
    )


@pytest.mark.e2e_auth
def test_cli_standalone_project_rename_on_closed_page(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Close the CLI's live Playwright page before it can issue a rename."""
    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "flow.google.com")
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "ui_automation")
    monkeypatch.setenv("GFLOW_CLI_INCIDENT_CAPTURE", "0")
    reset_settings()

    checkout_page = FlowApiClient._checkout_page
    closed = False

    async def checkout_closed_page(client: FlowApiClient) -> Any:
        nonlocal closed
        page = await checkout_page(client)
        await page.close()
        closed = True
        return page

    monkeypatch.setattr(FlowApiClient, "_checkout_page", checkout_closed_page)
    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    result = CliRunner().invoke(
        main, ["project", "rename", str(uuid.uuid4()), "unused", "--profile", profile, "--json"]
    )

    assert closed
    assert result.exit_code == 15, result.output
    error = json.loads(result.stdout)["error"]
    assert error["type"].endswith("/browser-session-closed")
    assert (error["exit_code"], error["charged"], error["next_action"], error["retryable"]) == (
        15,
        "no",
        "retry",
        True,
    )


# --- image without a project ---------------------------------------------------------------


@pytest.mark.e2e_image
def test_cli_image_t2i_without_a_project_at_three_four(e2e_env: dict[str, str]) -> None:
    """Both halves of #864 on the image path: no `--project`, and the 3:4 radio that
    flow.google.com now renders (refused with exit 36 before)."""
    result = _gflow(
        e2e_env, "image", "t2i", "a teal origami crane on a wooden table", "--aspect", "3:4"
    )

    assert _UUID.fullmatch(result["project_id"]), result
    files = [Path(i["local_path"]) for i in result["images"]]
    assert files and all(p.exists() and p.stat().st_size > 10_000 for p in files), result
    dims = result["images"][0]["dimensions"]
    assert abs(dims["width"] / dims["height"] - 3 / 4) < 0.02, dims


@pytest.mark.e2e_image
async def test_mcp_image_without_a_project(e2e_profile_dir: Path, auto_host: None) -> None:
    del e2e_profile_dir  # fixture selects the real authenticated gflow home
    result = await image_tools.gflow_generate_image(
        prompt="a teal origami crane on a wooden table",
        profile=os.environ["GFLOW_CLI_E2E_PROFILE"].strip(),
        wait=True,
    )

    assert result["status"] == "completed", result
    files = [Path(p) for p in result["files"]]
    assert files and all(p.exists() and p.stat().st_size > 10_000 for p in files)


# --- video without a project: up to the submit, never billed -------------------------------


def _abort_video_submits(monkeypatch: pytest.MonkeyPatch, captured: list[str]) -> None:
    """Every FlowApiClient in this process aborts a video submit before it leaves Chrome.

    The direct route posts from Python, not from Chrome, so a Chrome route cannot stop it:
    it is ended as not sent, and the retry loop takes the UI path the route aborts (#559,
    where the direct post billed a clip on each of three nights). The route goes on every
    context the client launches, because the UI fallback relaunches a headless browser
    headed, with a new context.
    """
    original = FlowApiClient._launch_persistent_context  # noqa: SLF001

    async def no_direct_video(self: DirectHttpTransport, **_kwargs: Any) -> None:
        raise not_sent("e2e_blocks_the_direct_video_submit")

    monkeypatch.setattr(DirectHttpTransport, "generate_video", no_direct_video)

    async def launch(self: FlowApiClient, kwargs: Any) -> Any:
        context = await original(self, kwargs)

        async def block(route: Any, request: Any) -> None:
            body = getattr(request, "post_data", None) or ""
            rpcid = migrated_composer.url_rpcid(str(request.url)) or migrated_composer.body_rpcid(
                body
            )
            if rpcid in migrated_composer.SUBMIT_RPCS:
                captured.append(rpcid)
                await route.abort()
                return
            await route.continue_()

        await context.route("**/batchexecute*", block)
        return context

    monkeypatch.setattr(FlowApiClient, "_launch_persistent_context", launch)


#: Flow replaces the submit control when the balance is short, so no submit can be reached.
_NO_CREDITS = "the profile's Veo balance is short of the default model (exit 37, not charged)"


def _skip_if_short_and_unbilled(
    error: dict[str, Any], capture: structlog.testing.LogCapture
) -> None:
    """Skip on a short balance, but only once the project half (#864) has been checked
    and only when the refusal reads not charged: a charged exit 37 is a failure."""
    if error.get("exit_code") != 37:
        return
    assert error.get("charged") == "no", error
    assert _created_a_project(capture), "no project was created before the refusal"
    pytest.skip(_NO_CREDITS)


def _created_a_project(capture: structlog.testing.LogCapture) -> bool:
    events = {str(e.get("event")) for e in capture.entries}
    return "migrated.project_created" in events


@pytest.mark.e2e_auth
async def test_video_without_a_project_reaches_the_submit(
    e2e_profile_dir: Path,
    auto_host: None,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """The client path CLI video commands take (`FlowApiClient.generate_video`).

    Built without a visibility setting, so it launches headed and never relaunches; the
    MCP twin below covers the headless launch and its headed UI fallback.
    """
    captured: list[str] = []
    _abort_video_submits(monkeypatch, captured)
    req = GenerateVideoRequest(
        prompt="a teal origami crane", mode=Mode.T2V, aspect=Aspect.LANDSCAPE
    )

    async with FlowApiClient(profile_dir=e2e_profile_dir) as client:
        try:
            with pytest.raises(TransportTimeoutError):
                await client.generate_video(req=req, poll_timeout_s=20.0, download=False)
        except InsufficientCreditsError as exc:
            _skip_if_short_and_unbilled(error_payload(exc)["error"], install_log_capture)
            raise

    assert captured, "no video submit was attempted"
    assert _created_a_project(install_log_capture)


@pytest.mark.e2e_auth
async def test_mcp_video_without_a_project_reaches_the_submit(
    e2e_profile_dir: Path,
    auto_host: None,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """The MCP twin: queue payload -> worker -> client, with `project_name` honoured."""
    del e2e_profile_dir
    captured: list[str] = []
    _abort_video_submits(monkeypatch, captured)

    result = await mcp_tools.gflow_generate_video(
        prompt="a teal origami crane",
        mode="t2v",
        aspect="16:9",
        profile=os.environ["GFLOW_CLI_E2E_PROFILE"].strip(),
        project_name=_title("mcp-video"),
        wait=True,
    )

    assert result["status"] != "completed", result
    _skip_if_short_and_unbilled(result.get("error") or {}, install_log_capture)
    assert captured, f"no video submit was attempted: {result}"
    assert _created_a_project(install_log_capture)
