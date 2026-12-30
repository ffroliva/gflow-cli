"""E2E: Flow's migrated ``flow.google.com`` host through the real transport.

Google is moving accounts from labs.google onto flow.google.com (#639). Under the
default ``GFLOW_CLI_FLOW_HOST=auto`` the new host is where every ``video t2v`` with
an existing project runs — on moved and unmoved accounts alike — so these tests
hold for any logged-in profile. They need a project id on that host::

    GFLOW_CLI_E2E_PROFILE=<profile> GFLOW_CLI_E2E_PROJECT=<project-uuid> \\
        uv run pytest -m e2e tests/e2e/test_migrated_host_e2e.py -v

Cost: the ``e2e_video`` test bills ONE 8 s clip (12 credits at the measured cohort
rate). The ``e2e_image`` tests use Flow's separate daily image quota.
Live evidence for the shipped build: ``docs/LIVE_VERIFICATION_v0.67.0.md``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import structlog

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.image import Aspect as ImageAspect
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.transports import migrated_composer
from gflow_cli.api.transports._common import flow_host_kind
from gflow_cli.api.transports._mc_common import SUBMIT_RPCS, batch_rpcids, url_rpcids
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.transports.ui_automation import UiAutomationTransport
from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode, VideoModel, VideoResult
from gflow_cli.config import reset_settings
from gflow_cli.errors import (
    FlowHostMigratedError,
    TransportTimeoutError,
    UiSelectorDriftError,
)
from gflow_cli.mcp import image_tools
from gflow_cli.mcp import tools as mcp_tools

pytestmark = pytest.mark.e2e

_PROJECT_ENV = "GFLOW_CLI_E2E_PROJECT"
_PROMPT = "a teal origami crane on a wooden table, slow push in"
_POLL_TIMEOUT_S = 600.0
# ogiZ0b serves flow-content.google; the Z9cAtf/iFxMud wire serves lh3 /asb/ (#1954).
_IMAGE_URL_PREFIXES = (
    "https://flow-content.google/image/",
    "https://lh3.googleusercontent.com/asb/",
)


def _project_id() -> str:
    pid = os.environ.get(_PROJECT_ENV, "").strip()
    if not pid:
        pytest.skip(f"{_PROJECT_ENV} must name an existing Flow project id (see module doc)")
    return pid


def _set_flow_host(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
    else:
        monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", value)
    reset_settings()


def _write_reference(path: Path) -> Path:
    """Write a real 1024x1024 PNG.

    Not a 1x1: Flow's upload answered ``maseQ`` 200 with **no media id** for a 64x64
    synthetic one (measured), which surfaces as MediaUploadRejectedError. The point of
    this test is the attach path, so the fixture has to clear whatever size floor the
    uploader applies rather than probe it.
    """
    import struct
    import zlib

    side = 1024

    def _chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (
            struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    # A simple gradient — real image content, and it compresses to a sane size.
    rows = bytearray()
    for y in range(side):
        rows.append(0)  # filter: none
        for x in range(side):
            rows += bytes(((x * 255) // side, (y * 255) // side, 128))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(bytes(rows), 6))
        + _chunk(b"IEND", b"")
    )
    path.write_bytes(png)
    return path


def _events(capture: structlog.testing.LogCapture, prefix: str) -> list[str]:
    return [str(e["event"]) for e in capture.entries if str(e["event"]).startswith(prefix)]


# The event each image route logs: ``direct.image_post`` for the ``ogiZ0b`` POST, the
# composer's settings step for the UI path. A run that took one route must not log the other.
_IMAGE_ROUTE_EVENTS = {"direct": "direct.image_post", "ui": "migrated.image_settings_applied"}


def _assert_image_route(capture: structlog.testing.LogCapture, route: object) -> None:
    """The log names the route the run reported, and only that route (no double post)."""
    assert route in _IMAGE_ROUTE_EVENTS, route
    events = [str(e.get("event")) for e in capture.entries]
    for name, event in _IMAGE_ROUTE_EVENTS.items():
        assert (event in events) is (name == route), (route, event, events)


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_migrated_host_serves_this_account(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$0: a direct load of flow.google.com/project/<id> renders the migrated
    editor for this account — moved or not (measured on both kinds 2026-09-05)."""
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    transport = UiAutomationTransport()
    try:
        await transport.setup(e2e_profile_dir)
        page = transport._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        await MigratedComposer().ensure_editor(page, project, timeout_s=45.0)
        assert flow_host_kind(page.url) == "migrated", page.url
        assert await page.locator(".settings-trigger-button").first.count() == 1
    finally:
        await transport.teardown()


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_end_frame_binds_the_second_chip_and_submits_interpolation(
    e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$0 (#639): the start+end interpolation contract, without billing a run.

    This is the e2e the feature owed. Generating to verify costs a Veo credit per
    run, so it is not re-runnable in review — instead both frames are really
    uploaded and bound (uploads are free), the submit is intercepted with
    ``route.abort()``, and the REQUEST BODY is asserted. Playwright hands us the
    body before it leaves the browser, so Flow never sees the submit and nothing
    is billed (memory: credit-free-route-abort-verification).

    Measured this way on 2026-09-17 (ffroliva, flow.google.com): rpc ``nprQif``,
    key ``omni_flash_i2v_8s_first_last``, both media ids present. The key differs
    by cohort (the contributor's account sends ``veo_3_1_interpolation_lite``),
    which is why the assertion is on key SHAPE, not a literal.
    """
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    start = _write_reference(tmp_path / "e2e-start.png")
    end = _write_reference(tmp_path / "e2e-end.png")

    transport = UiAutomationTransport()
    captured: list[dict[str, object]] = []
    try:
        await transport.setup(e2e_profile_dir)
        page = transport._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        composer = MigratedComposer()
        await composer.ensure_editor(page, project, timeout_s=45.0)

        pane = await composer._open_pane(page)  # noqa: SLF001 - production path
        await composer._select(page, pane, axis="mode", lig="videocam")  # noqa: SLF001
        await composer._select(  # noqa: SLF001
            page, pane, axis="submode", lig=migrated_composer.FRAMES_LIGATURE
        )
        await composer._close_pane(page, strict=True)  # noqa: SLF001

        start_id = await composer.attach_start_frame(page, project, start)
        end_id = await composer.attach_end_frame(page, project, end)
        assert start_id and end_id and start_id != end_id

        # Two bound chips is the driver's own readback — assert it on the live DOM.
        assert await page.locator(migrated_composer.BOUND_CHIP).count() == 2

        await composer.send_prompt(page, "a slow dolly between the two frames")

        async def block_submit(route: object, request: object) -> None:
            body = getattr(request, "post_data", None) or ""
            rpcid = migrated_composer.body_rpcid(body) or migrated_composer.url_rpcid(
                str(getattr(request, "url", ""))
            )
            if rpcid in migrated_composer.SUBMIT_RPCS:
                key = migrated_composer.MODEL_KEY.search(body)
                captured.append(
                    {
                        "rpcid": rpcid,
                        "model_key": key.group(0) if key else None,
                        "start": start_id in body,
                        "end": end_id in body,
                    }
                )
                await route.abort()  # type: ignore[attr-defined]  # never reaches Flow
                return
            await route.continue_()  # type: ignore[attr-defined]

        await page.route("**/batchexecute*", block_submit)
        submit = (
            page.locator("button")
            .filter(has=migrated_composer._ligature(page, "arrow_forward"))  # noqa: SLF001
            .first
        )
        await submit.click(timeout=15_000)
        for _ in range(40):
            if captured:
                break
            await page.wait_for_timeout(250)
    finally:
        await transport.teardown()

    assert captured, "the submit click produced no batchexecute request"
    hit = captured[0]
    assert hit["rpcid"] == migrated_composer.INTERPOLATION_SUBMIT_RPC, hit
    assert hit["start"] and hit["end"], hit
    key = str(hit["model_key"] or "")
    # Veo Lite `*_interpolation_*`, Veo Fast/Quality `*_i2v_s_*_fl` (#1594), Omni 1.1
    # `*_first_last*`, Omni 1.2 `*_i2v_fl_*` (#1178).
    fl = migrated_composer._I2V_FIRST_LAST_TOKEN  # pyright: ignore[reportPrivateUsage]
    assert "interpolation" in key or "first_last" in key or fl.search(key), hit


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_i2v_omni_submit_reaches_the_observer_at_zero_cost_1990(
    e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$0 (#1990): a real ``omni-1.2-flash`` i2v submit through ``submit_and_observe``.

    Every POST that carries this run's upload, a submit rpc or a video model key is aborted
    in the browser, on any endpoint, so Flow receives no submit. Asserts which rpc carried
    it and that the observer's timeout names what it saw.
    """
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    start = _write_reference(tmp_path / "e2e-1990.png")
    request = GenerateVideoRequest(
        prompt=_PROMPT,
        mode=Mode.I2V,
        model=VideoModel.OMNI_1_2_FLASH,
        aspect=Aspect.PORTRAIT,
        duration=5,
        start_image=start,
    )
    transport = UiAutomationTransport()
    aborted: list[tuple[str, list[str]]] = []
    try:
        await transport.setup(e2e_profile_dir)
        page = transport._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        composer = MigratedComposer()
        await composer.ensure_editor(page, project, timeout_s=45.0)
        await composer.apply_video_settings(page, request)
        start_id = await composer.attach_start_frame(page, project, start)
        await composer.send_prompt(page, _PROMPT)

        async def never_send_this_run(route: Any, sent: Any) -> None:
            body = migrated_composer.request_body(sent)
            url = str(sent.url)
            ids = batch_rpcids(url_rpcids(url), body)
            # Abort on any sign of a submit: the upload, a known submit rpc, a video key,
            # or a batchexecute whose body cannot be read.
            if sent.method == "POST" and (
                ("batchexecute" in url and not body)
                or start_id in body
                or set(ids) & set(SUBMIT_RPCS)
                or migrated_composer.MODEL_KEY.search(body)
            ):
                aborted.append((url.split("?")[0], ids))
                await route.abort()  # never reaches Flow
                return
            await route.fallback()

        # Installed before the driver's guard, so it runs after it.
        await page.route("**/*", never_send_this_run)
        with pytest.raises(TransportTimeoutError) as ei:
            await composer.submit_and_observe(
                page,
                poll_timeout_s=15.0,
                on_started=None,
                project_id=project,
                expect_media_id=start_id,
            )
    finally:
        await transport.teardown()

    print(f"\naborted: {[(u.rsplit('/', 1)[-1], ids) for u, ids in aborted]}\n{ei.value.detail}")
    submits = {i for _, ids in aborted for i in ids if i in SUBMIT_RPCS}
    assert submits, (aborted, str(ei.value))
    # The message opens by listing every submit rpc, so read only what it saw.
    _, marker, seen = ei.value.detail.partition("rpcs seen: ")
    assert marker and all(i in seen for i in submits), ei.value.detail


def _submit_rpcid(url: str, body: str) -> str | None:
    """The first submit rpc anywhere in a request's batch, as production detects it: a
    submit can ride second (``rpcids=uwAyfb,MZZa6b``, #1529), so the first id is not enough."""
    return next((r for r in batch_rpcids(url_rpcids(url), body) if r in SUBMIT_RPCS), None)


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_r2v_two_local_refs_bind_as_media_chips_at_zero_cost(
    e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$0 (#1581): two local references commit through the shared ``@`` picker as two media
    chips named after their uploads, and the aborted ``MZZa6b`` body carries both ids.

    ``_mention_by_name`` serves r2v and extend (and i2i local refs as a fallback); this
    covers the r2v composer. The submit guard is installed before the first mention.
    """
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    refs = tuple(_write_reference(tmp_path / n) for n in ("r2v_one.png", "r2v_two.png"))
    request = GenerateVideoRequest(prompt=_PROMPT, mode=Mode.R2V, reference_images=refs)
    transport = UiAutomationTransport()
    captured: list[dict[str, object]] = []
    ids: list[str] = []

    async def block_submit(route: Any, request: Any) -> None:
        # Installed before the first mention: a stray Enter in the composer is a submit.
        body = migrated_composer.request_body(request)
        rpcid = _submit_rpcid(str(request.url), body)
        if rpcid:
            captured.append({"rpcid": rpcid, "ids": [i in body for i in ids]})
            await route.abort()  # never reaches Flow
            return
        await route.fallback()

    try:
        await transport.setup(e2e_profile_dir)
        page = transport._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        composer = MigratedComposer()
        await composer.ensure_editor(page, project, timeout_s=45.0)
        await page.route(migrated_composer.BATCHEXECUTE_GLOB, block_submit)
        await composer.apply_video_settings(page, request)
        ids.extend(await composer.attach_references(page, project, refs))
        await composer.send_prompt(page, _PROMPT, append=True)
        chips = await composer.read_chips(page)
        assert not captured, f"a submit left before the click: {captured}"
        assert len(ids) == 2 and len(set(ids)) == 2, ids
        assert [c["reference_type"] for c in chips] == ["media", "media"], chips

        submit = (
            page.locator("button")
            .filter(has=migrated_composer._ligature(page, "arrow_forward"))  # noqa: SLF001
            .first
        )
        await submit.click(timeout=15_000)
        for _ in range(40):
            if captured:
                break
            await page.wait_for_timeout(250)
    finally:
        await transport.teardown()

    assert captured, "the submit click produced no batchexecute request"
    assert captured[0] == {"rpcid": "MZZa6b", "ids": [True, True]}


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_agent_mode_is_left_before_the_readiness_gate(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$0 (#749): Flow's agent-mode chip `hidden`s the settings trigger. Drive the
    account INTO agent mode, then prove `ensure_editor` gets it back out.

    Carries its own A/B control. Passing only the with-fix arm would not show the
    recovery works — the account might simply never have been in agent mode. So the
    control arm neuters `AGENT_MODE_CHIP` to a selector that cannot match and asserts
    the run fails; the fix arm restores it and asserts the run succeeds. Both arms
    stop before any submit, so this bills nothing.
    """
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    transport = UiAutomationTransport()
    try:
        await transport.setup(e2e_profile_dir)
        page = transport._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        composer = MigratedComposer()
        await composer.ensure_editor(page, project, timeout_s=45.0)

        # Into agent mode, through the toggle a user would click. `aria-pressed='false'`
        # is the same control before it is pressed. Both builds: the chip (2026-11-19) and
        # the switch (2026-11-20, #1384); literals, so the restore below does not depend
        # on the constants under test.
        chip = page.locator(
            "button.agent-mode-chip[aria-pressed='false'], "
            "flow-agent-mode-switch button.switch[aria-pressed='false']"
        ).first
        if not await chip.count():
            pytest.skip("this account's composer renders no agent-mode chip")
        await chip.click(timeout=10_000)
        await page.locator(migrated_composer.READY_ANCHOR).first.wait_for(
            state="hidden", timeout=15_000
        )
        try:
            # --- control: the recovery cannot fire -> the gate must still fail -----
            # `monkeypatch.context()`, never `undo()`: this is the function-scoped
            # instance the autouse `_isolate_settings` and the e2e `GFLOW_CLI_HOME`
            # were set through, and `undo()` pops the WHOLE stack — every line after it
            # would resolve against the developer's own catalog and profile store
            # (#86's pollution mode, reintroduced mid-test).
            with monkeypatch.context() as m:
                from gflow_cli.api.transports import _mc_agent_mode

                m.setattr(_mc_agent_mode, "AGENT_MODE_CHIP", "button.gflow-no-such-chip")
                # Pinned to the message, not just the class: without this the control
                # passes on ANY drift, including one raised by the recovery firing
                # wrongly, and stops discriminating the moment it matters.
                with pytest.raises(UiSelectorDriftError, match="did not become visible"):
                    await composer.ensure_editor(page, project, timeout_s=10.0)

            # --- fix: the recovery fires -> the classic composer comes back --------
            await composer.ensure_editor(page, project, timeout_s=45.0)
            assert await page.locator(migrated_composer.READY_ANCHOR).first.is_visible()
        finally:
            # Agent mode is remembered per ACCOUNT, server-side, so a test that turns it
            # on restores it — including when it failed. gflow 0.71.0 and earlier have no
            # recovery at all, so a chip left pressed here breaks every run a user makes
            # on that build until someone clicks it back in a browser.
            # Best-effort by construction: if the body failed BECAUSE something is
            # covering the chip, this click times out too, and an exception here would
            # replace the real assertion failure with a cleanup one.
            try:
                pressed = page.locator(
                    "button.agent-mode-chip[aria-pressed='true'], "
                    "flow-agent-mode-switch button.switch[aria-pressed='true']"
                ).first
                if await pressed.count():
                    await pressed.click(timeout=10_000)
            except Exception as cleanup_error:  # noqa: BLE001 - never mask the verdict
                print(f"agent-mode restore failed, chip may still be pressed: {cleanup_error}")
    finally:
        await transport.teardown()


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_kill_switch_keeps_exit_36_on_a_moved_account(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$0: with GFLOW_CLI_FLOW_HOST=labs.google a MOVED account must still get the
    distinct exit-36 error (never a selector-drift 23), before any submit.
    Skips on an unmoved account — there is nothing to switch off there."""
    project = _project_id()
    _set_flow_host(monkeypatch, "labs.google")
    transport = UiAutomationTransport()
    try:
        await transport.setup(e2e_profile_dir)
        page = transport._page  # noqa: SLF001
        assert page is not None
        if flow_host_kind(page.url) != "migrated":
            pytest.skip("profile is not on the migrated host; the kill switch has nothing to block")
        req = GenerateVideoRequest(prompt=_PROMPT, mode=Mode.T2V, aspect=Aspect.LANDSCAPE)
        with pytest.raises(FlowHostMigratedError) as exc_info:
            await transport.generate_video(request=req, project_id=project, download=False)
        assert "GFLOW_CLI_FLOW_HOST" in exc_info.value.remediation_hint
    finally:
        await transport.teardown()


@pytest.mark.asyncio
@pytest.mark.e2e_video
async def test_e2e_t2v_runs_on_flow_google_com_by_default(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Bills one clip. Under the default routing a t2v with a project is served by
    the new host on ANY account: the migrated composer must dispatch, observe the
    submit/status/result replies, and land a real mp4 — the five-layer ledger."""
    project = _project_id()
    _set_flow_host(monkeypatch, os.environ.get("GFLOW_CLI_E2E_FLOW_HOST") or None)
    # No duration unless asked, as in the i2v e2e: cohorts with no duration row for the
    # default model (#650, the #948 reporters) refuse a forced 8 s with a $0 exit 11.
    duration_env = os.environ.get("GFLOW_CLI_E2E_VIDEO_DURATION", "").strip()
    req = GenerateVideoRequest(
        prompt=_PROMPT,
        mode=Mode.T2V,
        aspect=Aspect.LANDSCAPE,
        duration=int(duration_env) if duration_env else None,
    )
    transport = UiAutomationTransport()
    try:
        await transport.setup(e2e_profile_dir)
        result: VideoResult = await transport.generate_video(
            request=req, project_id=project, out_dir=tmp_path, poll_timeout_s=_POLL_TIMEOUT_S
        )
    finally:
        await transport.teardown()

    # 1. The migrated composer handled it — not the labs driver.
    seen = _events(install_log_capture, "migrated.")
    for required in ("migrated.dispatch", "migrated.submit_observed", "migrated.result"):
        assert required in seen, f"{required} missing; migrated events: {seen}"
    assert not _events(install_log_capture, "ui_driver.migrated_host_bail")

    # 2. Terminal-success contract, same as the labs path.
    assert result.status.succeeded, result.status
    assert result.status.media_id and result.flow_operation_id
    assert result.project_id == project

    # 3. File-on-disk: an mp4 with its container magic, not a poster JPEG.
    assert result.local_path is not None and result.local_path.exists()
    body = result.local_path.read_bytes()
    assert body[4:8] == b"ftyp", body[:12]
    assert len(body) > 100_000, len(body)


@pytest.mark.asyncio
@pytest.mark.e2e_video
async def test_e2e_t2v_settles_from_the_listing_when_every_status_body_is_evicted_1484(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Bills one clip. #1484: Chrome evicts status reply bodies. With every `jwpduf` and
    `as29s` body on the generating page unreadable, the run must still settle from the
    project listing once Flow stops polling, and download the clip through its route."""
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api._generated import Response

    project = _project_id()
    _set_flow_host(monkeypatch, os.environ.get("GFLOW_CLI_E2E_FLOW_HOST") or None)
    real_text = Response.text
    evicted: list[str] = []

    async def text(self: Response) -> str:
        rpc = next((r for r in ("jwpduf", "as29s") if r in self.url), None)
        if rpc and "/edit/" not in self.frame.url:  # the clip route's as29s stays readable
            evicted.append(rpc)
            raise PlaywrightError(
                "Response.text: Protocol error (Network.getResponseBody): "
                "No data found for resource with given identifier"
            )
        return await real_text(self)

    monkeypatch.setattr(Response, "text", text)
    req = GenerateVideoRequest(prompt=_PROMPT, mode=Mode.T2V, aspect=Aspect.LANDSCAPE)
    transport = UiAutomationTransport()
    try:
        await transport.setup(e2e_profile_dir)
        result: VideoResult = await transport.generate_video(
            request=req, project_id=project, out_dir=tmp_path, poll_timeout_s=_POLL_TIMEOUT_S
        )
    finally:
        await transport.teardown()

    assert evicted, "no status body was evicted: the test exercised nothing"
    listing = [
        e
        for e in install_log_capture.entries
        if e["event"] == "migrated.status" and e.get("rpc") == "Zzl0ze"
    ]
    assert listing, "the run did not settle from the project listing"
    assert result.status.succeeded, result.status
    assert result.local_path is not None and result.local_path.exists()
    body = result.local_path.read_bytes()
    assert body[4:8] == b"ftyp" and len(body) > 100_000, body[:12]


@pytest.mark.asyncio
@pytest.mark.e2e_video
async def test_e2e_r2v_binds_local_references_on_the_migrated_host(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Bills one clip. Two LOCAL ``--ref`` files must upload through the editor, attach
    as `@` mentions, and ride the ``MZZa6b`` submit.

    The layer that matters is the last one. Chips in the DOM and ids in the log only
    prove Flow ACCEPTED the references; ``_r2v_body_problem`` asserting the submit body
    carries every uploaded id is what proves the run is the one the caller asked for —
    the failure mode being a full-price clip with none of them on it.

    Reaching ``migrated.result`` is NOT evidence that assertion fired. The run this test
    recorded predates the fix that armed the listener on the r2v path, and passed with the
    check unreachable; what it proves is the references bound, not that a lost one would
    have been caught. The assertion's own round trip is covered offline, at zero credits,
    by ``test_submit_arms_the_body_assertion_on_the_r2v_path``.
    """
    refs = tuple(_write_reference(tmp_path / name) for name in ("ref_one.png", "ref_two.png"))
    project = _project_id()
    _set_flow_host(monkeypatch, os.environ.get("GFLOW_CLI_E2E_FLOW_HOST") or None)
    req = GenerateVideoRequest(
        prompt=_PROMPT,
        mode=Mode.R2V,
        aspect=Aspect.PORTRAIT,
        reference_images=refs,
    )
    transport = UiAutomationTransport()
    try:
        await transport.setup(e2e_profile_dir)
        result: VideoResult = await transport.generate_video(
            request=req, project_id=project, out_dir=tmp_path, poll_timeout_s=_POLL_TIMEOUT_S
        )
    finally:
        await transport.teardown()

    # 1. The migrated composer handled it, through the reference stage.
    seen = _events(install_log_capture, "migrated.")
    for required in (
        "migrated.dispatch",
        "migrated.references_attached",
        "migrated.submit_observed",
        "migrated.result",
    ):
        assert required in seen, f"{required} missing; migrated events: {seen}"

    # 2. Both references uploaded and were attached — not one, not zero.
    attached = [
        e for e in install_log_capture.entries if e.get("event") == "migrated.references_attached"
    ]
    assert attached and attached[-1]["count"] == len(refs), attached
    assert len(attached[-1]["media_ids"]) == len(refs), attached

    # 3. Terminal success and a real mp4, same contract as t2v.
    assert result.status.succeeded, result.status
    assert result.local_path is not None and result.local_path.exists()
    body = result.local_path.read_bytes()
    assert body[4:8] == b"ftyp", body[:12]
    assert len(body) > 100_000, len(body)


@pytest.mark.asyncio
@pytest.mark.e2e_image
async def test_e2e_t2i_runs_on_a_moved_account(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """An account served flow.google.com returns an image, and the log names the route
    the run reported (``image.route``) and not the other one.

    Text-to-image at measured settings posts ``ogiZ0b`` directly (``direct.image_post``);
    under ``GFLOW_CLI_TRANSPORT=ui_automation``, or when the run falls back to the UI (a
    proxy, the agentic UI mode, a failed session read), the page-owned composer applies
    the settings (``migrated.image_settings_applied``).
    """
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    req = GenerateImageRequest(
        prompt="a teal origami crane on a wooden table", aspect=ImageAspect.LANDSCAPE
    )
    async with FlowApiClient(profile_dir=e2e_profile_dir, out_dir=tmp_path) as client:
        page = client._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        if flow_host_kind(page.url) != "migrated":
            pytest.skip("profile is not on the migrated host; the labs page mints fine")
        image = await client.generate_image(project_id=project, req=req)

    assert image.media_name and image.workflow_id
    assert image.fife_url.startswith(_IMAGE_URL_PREFIXES)
    assert image.dimensions[0] > 0 and image.dimensions[1] > 0
    _assert_image_route(install_log_capture, image.route)
    events = [str(e.get("event")) for e in install_log_capture.entries]
    assert "ui_driver.migrated_host_bail" not in events


def _spy_on_client_mint(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every client-side reCAPTCHA mint -- successful or not (#891)."""
    calls: list[str] = []
    original = FlowApiClient._mint_recaptcha_token  # noqa: SLF001

    async def spy(self: FlowApiClient, action: str) -> str:
        calls.append(action)
        return await original(self, action)

    monkeypatch.setattr(FlowApiClient, "_mint_recaptcha_token", spy)
    return calls


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_unported_image_form_is_refused_by_name(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#891, $0: an unported form on a fresh client is refused by the composer (exit 36,
    naming the model), not by the client's pre-mint -- which no longer runs."""
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    mints = _spy_on_client_mint(monkeypatch)
    req = GenerateImageRequest(prompt="a red cube", model=ImageModel.IMAGEN_3_5)
    async with FlowApiClient(profile_dir=e2e_profile_dir, out_dir=tmp_path) as client:
        page = client._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        if flow_host_kind(page.url) != "migrated":
            pytest.skip("profile is not served flow.google.com")
        with pytest.raises(FlowHostMigratedError, match="IMAGEN_3_5 model is not ported"):
            await client.generate_image(project_id=project, req=req)

    assert mints == []


@pytest.mark.asyncio
@pytest.mark.e2e_image
async def test_e2e_warm_client_refuses_an_unported_form_after_a_success(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#891: after a successful UI-path image the page is parked on ``about:blank`` (a
    direct call leaves it on the project). The old client pre-mint ran on the parked page
    and raised RecaptchaError ("the Flow editor page may have failed to load") instead of
    exit 36. One image of the daily cap; the second call is refused before submit."""
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    mints = _spy_on_client_mint(monkeypatch)
    async with FlowApiClient(profile_dir=e2e_profile_dir, out_dir=tmp_path) as client:
        page = client._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        if flow_host_kind(page.url) != "migrated":
            pytest.skip("profile is not served flow.google.com")
        image = await client.generate_image(
            project_id=project, req=GenerateImageRequest(prompt="a plain matte grey cube")
        )
        assert image.media_name
        page_url = client._page.url if client._page is not None else None  # noqa: SLF001
        if image.route == "direct":
            assert page_url is not None and project in page_url, page_url
        else:
            assert page_url == "about:blank", page_url

        with pytest.raises(FlowHostMigratedError, match="IMAGEN_3_5 model is not ported"):
            await client.generate_image(
                project_id=project,
                req=GenerateImageRequest(prompt="a red cube", model=ImageModel.IMAGEN_3_5),
            )

    assert mints == []


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_mcp_retired_image_model_is_refused_before_a_mint(
    e2e_profile_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2068 MCP, $0: the queued tool refuses a retired model before any token is minted."""
    del e2e_profile_dir  # fixture selects the real authenticated gflow home
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    mints = _spy_on_client_mint(monkeypatch)
    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()

    result = await image_tools.gflow_generate_image(
        prompt="a red cube",
        model="imagen4",
        profile=profile,
        project=project,
        wait=True,
    )

    assert result["status"] == "failed", result
    blob = str(result)
    assert "IMAGEN_3_5" in blob and "was retired by Flow" in blob, result
    assert mints == []


@pytest.mark.asyncio
@pytest.mark.e2e_image
async def test_e2e_mcp_i2i_runs_on_the_migrated_host(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The MCP twin carries a local reference through queue decode and ``ogiZ0b``."""
    del e2e_profile_dir  # fixture selects the real authenticated gflow home
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    reference = _write_reference(tmp_path / "migrated-mcp-i2i.png")

    result = await image_tools.gflow_generate_image(
        prompt="turn the gradient reference into a folded-paper landscape",
        model="nano3",  # an image model Flow still offers; nano-pro leaves on 2026-12-22
        aspect="16:9",
        reference_images=[str(reference)],
        profile=profile,
        project=project,
        wait=True,
    )

    assert result["status"] == "completed", result
    assert result["params"]["reference_images"] == [str(reference)]
    files = [Path(path) for path in result["files"]]
    assert files and all(path.exists() and path.stat().st_size > 10_000 for path in files)


@pytest.mark.asyncio
@pytest.mark.e2e_image
async def test_e2e_mcp_t2i_reports_the_seed_flow_used(
    e2e_profile_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1013: the MCP image result carries the seed Flow chose, never a requested one."""
    del e2e_profile_dir
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    result = await image_tools.gflow_generate_image(
        prompt="a single smooth grey pebble on white sand",
        profile=os.environ["GFLOW_CLI_E2E_PROFILE"].strip(),
        project=project,
        wait=True,
    )
    assert result["status"] == "completed", result
    assert isinstance(result["seed"], int) and result["seed"] > 0, result
    assert "seed" not in result["params"], result


def _selected(capture: structlog.testing.LogCapture, *events: str) -> list[dict[str, object]]:
    return [dict(e) for e in capture.entries if str(e.get("event")) in events]


@pytest.mark.asyncio
@pytest.mark.e2e_image
async def test_e2e_t2i_binds_nano2_lite_on_the_migrated_host(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """#787: `--model nano2-lite` reaches the picker and picks the Lite row, not "Nano
    Banana 2" (the matcher excludes Lite from NARWHAL, so the two must not collide).
    The picker label is the only surface that names the tier; the generated image
    itself carries no model attribution (2026-09-11 nano2-lite spike)."""
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    req = GenerateImageRequest(
        prompt="a teal origami crane on a wooden table",
        aspect=ImageAspect.LANDSCAPE,
        model=ImageModel.HARBOR_SEAL,
    )
    async with FlowApiClient(profile_dir=e2e_profile_dir, out_dir=tmp_path) as client:
        page = client._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        if flow_host_kind(page.url) != "migrated":
            pytest.skip("profile is not on the migrated host")
        image = await client.generate_image(project_id=project, req=req)

    assert image.media_name and image.fife_url.startswith(_IMAGE_URL_PREFIXES)
    picks = _selected(
        install_log_capture,
        "migrated.image_model_selected",
        "migrated.image_model_already_selected",
    )
    assert picks, "no model-picker event: the picker step never ran"
    assert picks[-1]["requested"] == "HARBOR_SEAL", picks
    assert "Lite" in str(picks[-1]["model"]), picks


@pytest.mark.asyncio
@pytest.mark.e2e_image
async def test_e2e_mcp_t2i_accepts_the_nano2_lite_alias(
    e2e_profile_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """The MCP twin: the `nano2-lite` alias survives the queue payload and the worker."""
    del e2e_profile_dir
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    result = await image_tools.gflow_generate_image(
        prompt="a teal origami crane on a wooden table",
        model="nano2-lite",
        aspect="16:9",
        profile=os.environ["GFLOW_CLI_E2E_PROFILE"].strip(),
        project=project,
        wait=True,
    )
    assert result["status"] == "completed", result
    picks = _selected(
        install_log_capture,
        "migrated.image_model_selected",
        "migrated.image_model_already_selected",
    )
    assert picks and picks[-1]["requested"] == "HARBOR_SEAL", picks


@pytest.mark.asyncio
@pytest.mark.e2e_image
async def test_e2e_t2i_binds_nano3_on_the_migrated_host(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """#1922: `--model nano3` reaches the UI picker under `ui_automation` and picks
    Nano Banana 3."""
    project = _project_id()
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "ui_automation")
    _set_flow_host(monkeypatch, None)
    req = GenerateImageRequest(
        prompt="a teal origami crane on a wooden table",
        aspect=ImageAspect.LANDSCAPE,
        model=ImageModel.BELUGA_THINKING_MED,
    )
    async with FlowApiClient(profile_dir=e2e_profile_dir, out_dir=tmp_path) as client:
        page = client._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        if flow_host_kind(page.url) != "migrated":
            pytest.skip("profile is not on the migrated host")
        image = await client.generate_image(project_id=project, req=req)

    assert image.media_name and image.fife_url.startswith(_IMAGE_URL_PREFIXES)
    picks = _selected(
        install_log_capture,
        "migrated.image_model_selected",
        "migrated.image_model_already_selected",
    )
    assert picks, "no model-picker event: the picker step never ran"
    assert picks[-1]["requested"] == "BELUGA_THINKING_MED", picks
    assert "Nano Banana 3" in str(picks[-1]["model"]), picks


@pytest.mark.asyncio
@pytest.mark.e2e_image
async def test_e2e_mcp_t2i_accepts_the_nano3_alias(
    e2e_profile_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """#1922 MCP twin: the `nano3` alias survives the queue payload and the worker."""
    del e2e_profile_dir
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    result = await image_tools.gflow_generate_image(
        prompt="a teal origami crane on a wooden table",
        model="nano3",
        aspect="16:9",
        profile=os.environ["GFLOW_CLI_E2E_PROFILE"].strip(),
        project=project,
        wait=True,
    )
    assert result["status"] == "completed", result
    picks = _selected(
        install_log_capture,
        "migrated.image_model_selected",
        "migrated.image_model_already_selected",
    )
    if result["route"] == "direct":  # BELUGA_THINKING_MED at 16:9 is measured: no picker runs
        frames = _selected(install_log_capture, "direct.frame_built")
        assert frames and frames[-1]["model"] == "BELUGA_THINKING_MED", frames
        assert not picks, picks
    else:
        assert picks and picks[-1]["requested"] == "BELUGA_THINKING_MED", picks


@pytest.mark.asyncio
@pytest.mark.e2e_image
async def test_e2e_mcp_t2i_accepts_the_nano2_1_alias(
    e2e_profile_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """#1038: `nano2.1`, the name Flow's menu shows, picks the same tier as `nano2`."""
    del e2e_profile_dir
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    result = await image_tools.gflow_generate_image(
        prompt="a teal origami crane on a wooden table",
        model="nano2.1",
        aspect="16:9",
        profile=os.environ["GFLOW_CLI_E2E_PROFILE"].strip(),
        project=project,
        wait=True,
    )
    assert result["status"] == "completed", result
    picks = _selected(
        install_log_capture,
        "migrated.image_model_selected",
        "migrated.image_model_already_selected",
    )
    if result["route"] == "direct":  # NARWHAL at 16:9 is measured: no picker runs
        frames = _selected(install_log_capture, "direct.frame_built")
        assert frames and frames[-1]["model"] == "NARWHAL", frames
        assert not picks, picks
    else:
        assert picks and picks[-1]["requested"] == "NARWHAL", picks
        assert "2.1" in str(picks[-1]["model"]), picks


@pytest.mark.asyncio
@pytest.mark.e2e_video
async def test_e2e_t2v_selects_a_resolution_on_omni(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Bills one clip. #787: `--resolution 720p` on Omni 1.2 (omni_flash before #1375)
    turns the radio aria-checked before submit and the clip still lands."""
    project = _project_id()
    _set_flow_host(monkeypatch, os.environ.get("GFLOW_CLI_E2E_FLOW_HOST") or None)
    req = GenerateVideoRequest(
        prompt=_PROMPT,
        mode=Mode.T2V,
        aspect=Aspect.LANDSCAPE,
        model=VideoModel.OMNI_1_2_FLASH,
        resolution="720p",
    )
    transport = UiAutomationTransport()
    try:
        await transport.setup(e2e_profile_dir)
        result: VideoResult = await transport.generate_video(
            request=req, project_id=project, out_dir=tmp_path, poll_timeout_s=_POLL_TIMEOUT_S
        )
    finally:
        await transport.teardown()

    picks = _selected(
        install_log_capture, "migrated.resolution_selected", "migrated.resolution_already_selected"
    )
    assert picks and picks[-1]["resolution"] == "720p", picks
    assert result.status.succeeded, result.status
    assert result.local_path is not None and result.local_path.read_bytes()[4:8] == b"ftyp"


@pytest.mark.asyncio
@pytest.mark.e2e_video
async def test_e2e_mcp_t2v_carries_resolution_through_the_queue(
    e2e_profile_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Bills one clip. The MCP twin: `resolution` survives payload -> codec -> composer."""
    del e2e_profile_dir
    project = _project_id()
    _set_flow_host(monkeypatch, os.environ.get("GFLOW_CLI_E2E_FLOW_HOST") or None)
    result = await mcp_tools.gflow_generate_video(
        prompt=_PROMPT,
        mode="t2v",
        aspect="16:9",
        model="omni_1_2_flash",
        resolution="360p",
        profile=os.environ["GFLOW_CLI_E2E_PROFILE"].strip(),
        project=project,
        wait=True,
    )
    assert result["status"] == "completed", result
    picks = _selected(
        install_log_capture, "migrated.resolution_selected", "migrated.resolution_already_selected"
    )
    assert picks and picks[-1]["resolution"] == "360p", picks
