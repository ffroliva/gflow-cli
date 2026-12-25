"""E2E: image-to-video from a LOCAL start frame on Flow's migrated ``flow.google.com``
host (#639, slice 1), through the real transport.

The start frame goes in the way the editor takes it — the toolbar Upload entry, the
app's own ``maseQ`` upload, the Frames picker searched by file name — and the run is
trusted only once the app's submit *request* carries that upload's media id with an
i2v model key. These tests need a project id on that host::

    GFLOW_CLI_E2E_PROFILE=<profile> GFLOW_CLI_E2E_PROJECT=<project-uuid> \\
        uv run pytest -m e2e tests/e2e/test_migrated_i2v_e2e.py -v

Cost: the ``e2e_video`` test bills ONE clip at the account's cohort rate. The
``e2e_auth`` tests spend nothing — they upload and bind a probe image and either stop
before submit or abort the outgoing ``eb1hJf`` request in the browser before it leaves,
never billing (the upload stays in the project's library, like any upload).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import random
import re
from pathlib import Path
from typing import Any

import pytest
import structlog
from playwright.async_api import Route

from gflow_cli.api.transports._common import flow_host_kind
from gflow_cli.api.transports._mc_common import (
    BATCHEXECUTE_GLOB,
    DIRECT_COMMAND_CHANNEL_FRAGMENT,
    DIRECT_COMMAND_SUBMIT_RPC,
    SUBMIT_RPCS,
    _at,
    _i2v_body_problem,
    _ligature,
    batch_rpcids,
    carries_rpc,
    request_body,
    url_rpcids,
)
from gflow_cli.api.transports.migrated_composer import BOUND_CHIP, MigratedComposer
from gflow_cli.api.transports.migrated_extend import ASPECT_BY_INDEX, _decode_rpc_frames
from gflow_cli.api.transports.ui_automation import UiAutomationTransport
from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode, VideoModel, VideoResult
from gflow_cli.config import reset_settings
from gflow_cli.paths import jpeg_exif_orientation

pytestmark = pytest.mark.e2e

_PROJECT_ENV = "GFLOW_CLI_E2E_PROJECT"
_PROMPT = "the sphere slowly rolls to the right, soft studio light"
_POLL_TIMEOUT_S = 600.0
_SUBMIT_ABORT_WAIT_S = 30.0
_MIN_LARGE_BYTES = 1_048_576
_VIDEO_SUBMIT_RPCS = frozenset(SUBMIT_RPCS) - {DIRECT_COMMAND_SUBMIT_RPC}
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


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


def _probe_png(directory: Path, name: str) -> Path:
    """A real 256x256 PNG (a blue sphere on grey) — Flow's upload endpoint rejects
    a bare header-only file, and the picker lists the upload under this name."""
    from PIL import Image, ImageDraw  # dev dependency; e2e runs with the dev group

    img = Image.new("RGB", (256, 256), (70, 70, 70))
    ImageDraw.Draw(img).ellipse((64, 64, 192, 192), fill=(40, 90, 220))
    path = directory / name
    img.save(path, format="PNG")
    return path


def _events(capture: structlog.testing.LogCapture, prefix: str) -> list[dict[str, object]]:
    return [dict(e) for e in capture.entries if str(e["event"]).startswith(prefix)]


def _dump_events(capture: structlog.testing.LogCapture, out_dir: Path) -> None:
    """The captured timeline is the verification evidence; the LogCapture processor
    keeps it off stdout, so write it next to the run's other artifacts."""
    (out_dir / "migrated-events.json").write_text(
        json.dumps(
            [
                {k: str(v) for k, v in e.items()}
                for e in capture.entries
                if str(e["event"]).startswith(("migrated.", "ui_driver."))
            ],
            indent=1,
        ),
        encoding="utf-8",
    )


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_start_frame_uploads_and_binds_on_the_migrated_host(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """$0: on the real migrated editor the attach stage uploads a probe PNG (the
    app's ``maseQ`` reply names a media id), finds it in the Frames picker under its
    file name and binds it on the Start chip — measured, not submitted.

    Also proves the #125 default live: the request carries no model, and the editor
    must be driven to veo-lite rather than left on whatever tier it remembered."""
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    frame = _probe_png(tmp_path, f"gflow-e2e-probe-{os.getpid()}.png")
    transport = UiAutomationTransport()
    try:
        await transport.setup(e2e_profile_dir)
        page = transport._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        composer = MigratedComposer()
        await composer.ensure_editor(page, project, timeout_s=45.0)
        assert flow_host_kind(page.url) == "migrated", page.url
        await composer.apply_video_settings(
            page,
            GenerateVideoRequest(
                prompt=_PROMPT, mode=Mode.I2V, aspect=Aspect.LANDSCAPE, start_image=frame
            ),
        )
        media_id = await composer.attach_start_frame(page, project, frame)
        assert _UUID.match(media_id), media_id
        assert await page.locator(BOUND_CHIP).count() >= 1
    finally:
        await transport.teardown()

    _dump_events(install_log_capture, tmp_path)
    uploaded = _events(install_log_capture, "migrated.frame_uploaded")
    bound = _events(install_log_capture, "migrated.frame_bound")
    assert uploaded and uploaded[0]["media_id"] == media_id
    assert bound and bound[0]["media_id"] == media_id
    assert frame.name not in str(uploaded)  # the file name never reaches a log line

    # #125 live: no model was requested, so the composer must have bound the i2v
    # default and driven the picker to it (or read it back as already selected).
    # The cohort that auto-closes must never have needed the #792 confirm — otherwise
    # "the $0 e2e passed" would be hiding a grace-wait race rather than proving it absent.
    assert not _events(install_log_capture, "migrated.frame_confirm_clicked")
    assert _events(install_log_capture, "migrated.i2v_model_defaulted")
    selected = _events(install_log_capture, "migrated.model_selected") or _events(
        install_log_capture, "migrated.model_already_selected"
    )
    assert selected, "the model picker was never touched for an i2v run with no --model"
    # `requested` is the enum value, not the menu label: the label is a product name
    # this account renders, and the assertion must hold on a non-English profile too.
    assert selected[0]["requested"] == "veo_3_1_lite", selected[0]


@pytest.mark.asyncio
@pytest.mark.e2e_video
async def test_e2e_i2v_from_a_local_start_frame_runs_on_flow_google_com(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Bills one clip. Under the default routing an i2v with a local start frame and
    a project is served by the new host: upload observed, chip bound, the ``eb1hJf``
    submit body carrying the upload's media id, then the five-layer ledger."""
    project = _project_id()
    _set_flow_host(monkeypatch, os.environ.get("GFLOW_CLI_E2E_FLOW_HOST") or None)
    frame = _probe_png(tmp_path, f"gflow-e2e-i2v-{os.getpid()}.png")
    # No duration unless asked: in the Frames submode this cohort's pane renders no
    # duration row for the default tier (#650), and forcing one is a $0 exit 11.
    duration_env = os.environ.get("GFLOW_CLI_E2E_VIDEO_DURATION", "").strip()
    req = GenerateVideoRequest(
        prompt=_PROMPT,
        mode=Mode.I2V,
        aspect=Aspect.LANDSCAPE,
        start_image=frame,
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
        _dump_events(install_log_capture, tmp_path)

    # 1. The migrated composer handled it as i2v — upload, bind, then the i2v submit.
    events = [str(e["event"]) for e in install_log_capture.entries]
    for required in (
        "migrated.dispatch",
        "migrated.frame_uploaded",
        "migrated.frame_bound",
        "migrated.submit_observed",
        "migrated.result",
    ):
        assert required in events, f"{required} missing; migrated events: {events}"
    observed = _events(install_log_capture, "migrated.submit_observed")[0]
    assert observed["rpc"] == "eb1hJf", observed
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
@pytest.mark.e2e_auth
async def test_e2e_the_pickers_confirm_is_clickable_on_the_real_frames_picker(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """$0: drive #792's confirm branch against REAL Flow on a cohort that does not need it.

    The stuck picker itself is a cohort Google has not put us in — that half stays a named
    blocker. But *"does the confirm gflow would click actually resolve, take a click, and
    leave the chip bound"* is answerable here, and answering it needs one constant: with
    the grace wait driven to expiry, every run enters the branch. Without this the branch
    would ship having never executed against the live DOM at all, which is the difference
    between a named blocker and an unrun claim.
    """

    project = _project_id()
    _set_flow_host(monkeypatch, None)
    from gflow_cli.api.transports import _mc_upload_frame

    # Expire the grace before Flow can possibly auto-close: forces the confirm branch.
    monkeypatch.setattr(_mc_upload_frame, "FRAME_COMMIT_GRACE_S", 0.001)
    frame = _probe_png(tmp_path, f"gflow-e2e-confirm-{os.getpid()}.png")
    transport = UiAutomationTransport()
    try:
        await transport.setup(e2e_profile_dir)
        page = transport._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        composer = MigratedComposer()
        await composer.ensure_editor(page, project, timeout_s=45.0)
        await composer.apply_video_settings(
            page,
            GenerateVideoRequest(
                prompt=_PROMPT, mode=Mode.I2V, aspect=Aspect.LANDSCAPE, start_image=frame
            ),
        )
        media_id = await composer.attach_start_frame(page, project, frame)
        assert _UUID.match(media_id), media_id
        assert await page.locator(BOUND_CHIP).count() >= 1
    finally:
        await transport.teardown()

    _dump_events(install_log_capture, tmp_path)
    # The branch was entered — that is the whole point of the monkeypatch. Either the
    # confirm was there and took the click, or the picker had already closed and it was
    # correctly skipped; both are passes, and BOTH are now observed rather than argued.
    clicked = _events(install_log_capture, "migrated.frame_confirm_clicked")
    missed = _events(install_log_capture, "migrated.frame_confirm_click_missed")
    assert not missed, "the confirm resolved but would not take the click"
    assert _events(install_log_capture, "migrated.frame_bound"), "the chip did not bind"
    # Record which arm ran, so the ledger says what was actually measured.
    print(f"confirm_clicked={bool(clicked)}")


# --- #686: migrated i2v edge cases at zero cost (route-aborted eb1hJf) --------


def _large_noise_png(directory: Path, name: str) -> Path:
    """Deterministic RGB noise PNG strictly larger than 1 MiB (~1.69 MiB); no binary committed."""
    from PIL import Image

    side = 768
    raw = random.Random(686).randbytes(side * side * 3)  # noqa: S311 - deterministic test pixels
    path = directory / name
    Image.frombytes("RGB", (side, side), raw).save(path, format="PNG")
    assert path.stat().st_size > _MIN_LARGE_BYTES, path.stat().st_size
    return path


def _exif_jpeg(directory: Path, name: str, *, orientation: int = 6) -> Path:
    """Real non-square JPEG carrying EXIF metadata including Orientation (the labs 400 class)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 480), (70, 70, 70))
    ImageDraw.Draw(img).ellipse((160, 80, 480, 400), fill=(40, 90, 220))
    exif = img.getexif()
    exif[0x0112] = orientation  # Orientation (6 = Rotate 90 CW)
    exif[0x010F] = "gflow-e2e"  # Make
    exif[0x0110] = "i2v-686"  # Model
    exif[0x0131] = "Pillow"  # Software
    path = directory / name
    img.save(path, format="JPEG", exif=exif.tobytes(), quality=90)
    assert jpeg_exif_orientation(path.read_bytes()) == orientation
    return path


def _parse_eb1hjf_entries(body: str) -> list[dict[str, Any]]:
    """Extract sanitized ``eb1hJf`` entry fields without keeping ``ctx`` or reCAPTCHA tokens."""
    entries: list[dict[str, Any]] = []
    for frame in _decode_rpc_frames("eb1hJf", body):
        raw_entries = _at(frame, 0)
        if not isinstance(raw_entries, list):
            continue
        for item in raw_entries:
            if not isinstance(item, list):
                continue
            model_key = _at(item, 1)
            aspect_slot = _at(item, 2)
            start_id = _at(item, 4, 1)
            entries.append(
                {
                    "model_key": model_key if isinstance(model_key, str) else "",
                    "aspect_slot": aspect_slot,
                    "aspect": (
                        ASPECT_BY_INDEX.get(aspect_slot) if isinstance(aspect_slot, int) else None
                    ),
                    "media_id": start_id if isinstance(start_id, str) else None,
                }
            )
    return entries


async def _capture_aborted_i2v_submit(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
    request: GenerateVideoRequest,
) -> tuple[str, list[dict[str, Any]]]:
    """Upload, bind, apply settings, click submit, abort the outgoing submit at $0,
    and return ``(uploaded_media_id, parsed_eb1hjf_entries)``."""
    project = _project_id()
    _set_flow_host(monkeypatch, None)
    # Keep the run on the classic batchexecute composer where the route guard applies.
    monkeypatch.setenv("GFLOW_CLI_AGENT_CENTRIC_COMPOSER", "0")
    reset_settings()
    assert request.start_image is not None

    captured: list[dict[str, Any]] = []
    bound_media_id: dict[str, str | None] = {"id": None}
    first_submit = asyncio.Event()
    enough_entries = asyncio.Event()

    async def block_submit(route: Route) -> None:
        if not carries_rpc(route.request, _VIDEO_SUBMIT_RPCS):
            await route.fallback()
            return
        body = request_body(route.request)
        ids = batch_rpcids(url_rpcids(str(route.request.url)), body)
        # Abort before parsing so no parser error can ever let a billed submit reach Flow.
        with contextlib.suppress(Exception):
            await route.abort("aborted")
        rpc = next((r for r in ids if r in _VIDEO_SUBMIT_RPCS), "")
        mid = bound_media_id["id"]
        # Judge and extract here: the raw body carries a reCAPTCHA token and is discarded.
        problem = (
            "submit left the browser before start frame bound"
            if mid is None
            else _i2v_body_problem(body, rpc, mid, prompt=request.prompt)
        )
        entries = _parse_eb1hjf_entries(body) if rpc == "eb1hJf" else []
        captured.append({"rpc": rpc, "problem": problem, "entries": entries})
        first_submit.set()
        if sum(len(hit["entries"]) for hit in captured) >= request.count:
            enough_entries.set()

    async def block_webchannel(route: Route) -> None:
        with contextlib.suppress(Exception):
            await route.abort("aborted")

    transport = UiAutomationTransport()
    try:
        await transport.setup(e2e_profile_dir)
        page = transport._page  # noqa: SLF001 - the e2e reads the live page
        assert page is not None
        # Context-level billing guards stay installed for the entire test.
        await page.context.route(BATCHEXECUTE_GLOB, block_submit)
        await page.context.route(f"**{DIRECT_COMMAND_CHANNEL_FRAGMENT}**", block_webchannel)

        composer = MigratedComposer()
        surface = await composer.ensure_editor(page, project, timeout_s=45.0)
        if surface == "agent_only":
            pytest.skip("account served agent-only composer (#799); i2v needs classic composer")
        assert flow_host_kind(page.url) == "migrated", page.url

        await composer.apply_video_settings(page, request)
        media_id = await composer.attach_start_frame(page, project, request.start_image)
        assert _UUID.match(media_id), media_id
        bound_media_id["id"] = media_id
        assert await page.locator(BOUND_CHIP).count() >= 1

        await composer.send_prompt(page, request.prompt)
        submit = page.locator("button").filter(has=_ligature(page, "arrow_forward")).first
        await composer._await_submit_enabled(  # noqa: SLF001
            page,
            submit,
            disabled="submit button stayed disabled",
            missing="submit button missing",
        )
        await composer._click(page, submit, named="submit", timeout=15_000)  # noqa: SLF001

        await asyncio.wait_for(first_submit.wait(), timeout=_SUBMIT_ABORT_WAIT_S)
        if request.count > 1 and not enough_entries.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(enough_entries.wait(), timeout=2.0)
    finally:
        await transport.teardown()
        _dump_events(install_log_capture, tmp_path)

    assert captured, "the submit click produced no batchexecute submit request"
    for hit in captured:
        assert hit["rpc"] == "eb1hJf", hit
        assert hit["problem"] is None, f"eb1hJf body rejected: {hit['problem']}"
    all_entries = [entry for hit in captured for entry in hit["entries"]]
    return media_id, all_entries


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_i2v_duration_in_frames_submode_at_zero_cost(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """$0 (#686): ``--duration 5`` on Omni 1.2 Flash in the Frames submode drives the
    duration slider and sends an ``eb1hJf`` submit carrying the 5 s i2v model key and
    the uploaded start frame id (aborted before leaving the browser)."""
    frame = _probe_png(tmp_path, f"gflow-e2e-i2v-dur-{os.getpid()}.png")
    req = GenerateVideoRequest(
        prompt=_PROMPT,
        mode=Mode.I2V,
        model=VideoModel.OMNI_1_2_FLASH,
        aspect=Aspect.LANDSCAPE,
        duration=5,
        start_image=frame,
    )
    media_id, entries = await _capture_aborted_i2v_submit(
        e2e_profile_dir, tmp_path, monkeypatch, install_log_capture, req
    )
    assert len(entries) == 1, entries
    entry = entries[0]
    assert entry["media_id"] == media_id, entry
    assert entry["aspect"] == "16:9", entry
    assert re.search(r"^macaron_cookie_i2v_5s(?:_|$)", entry["model_key"]), entry


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_i2v_large_start_frame_over_1mb_at_zero_cost(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """$0 (#686): a start frame larger than 1 MiB uploads inline via ``maseQ`` within the
    60 s budget, binds in the Frames picker, and lands in the aborted ``eb1hJf`` submit."""
    frame = _large_noise_png(tmp_path, f"gflow-e2e-i2v-large-{os.getpid()}.png")
    req = GenerateVideoRequest(
        prompt=_PROMPT,
        mode=Mode.I2V,
        aspect=Aspect.LANDSCAPE,
        start_image=frame,
    )
    media_id, entries = await _capture_aborted_i2v_submit(
        e2e_profile_dir, tmp_path, monkeypatch, install_log_capture, req
    )
    assert len(entries) == 1, entries
    entry = entries[0]
    assert entry["media_id"] == media_id, entry
    assert entry["aspect"] == "16:9", entry
    assert "_i2v_" in entry["model_key"], entry


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_i2v_jpeg_with_exif_orientation_at_zero_cost(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """$0 (#686): a JPEG carrying EXIF metadata including Orientation=6 (the labs 400
    class) uploads via ``maseQ``, binds on Start, and carries its media id on ``eb1hJf``."""
    frame = _exif_jpeg(tmp_path, f"gflow-e2e-i2v-exif-{os.getpid()}.jpg", orientation=6)
    req = GenerateVideoRequest(
        prompt=_PROMPT,
        mode=Mode.I2V,
        aspect=Aspect.LANDSCAPE,
        start_image=frame,
    )
    media_id, entries = await _capture_aborted_i2v_submit(
        e2e_profile_dir, tmp_path, monkeypatch, install_log_capture, req
    )
    assert len(entries) == 1, entries
    entry = entries[0]
    assert entry["media_id"] == media_id, entry
    assert entry["aspect"] == "16:9", entry
    assert "_i2v_" in entry["model_key"], entry


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_i2v_portrait_aspect_at_zero_cost(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """$0 (#686): portrait ``9:16`` binds the portrait radio in Frames mode and sends
    aspect slot 1 (``9:16``) with the uploaded start frame id on ``eb1hJf``."""
    frame = _probe_png(tmp_path, f"gflow-e2e-i2v-portrait-{os.getpid()}.png")
    req = GenerateVideoRequest(
        prompt=_PROMPT,
        mode=Mode.I2V,
        aspect=Aspect.PORTRAIT,
        start_image=frame,
    )
    media_id, entries = await _capture_aborted_i2v_submit(
        e2e_profile_dir, tmp_path, monkeypatch, install_log_capture, req
    )
    assert len(entries) == 1, entries
    entry = entries[0]
    assert entry["media_id"] == media_id, entry
    assert entry["aspect_slot"] == 1 and entry["aspect"] == "9:16", entry
    assert "_i2v_" in entry["model_key"], entry


@pytest.mark.asyncio
@pytest.mark.e2e_auth
async def test_e2e_i2v_count_two_at_zero_cost(
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """$0 (#686): ``--count 2`` selects ``x2`` in Frames mode and sends two ``eb1hJf``
    entries, each carrying the uploaded start frame id, aspect, and i2v model key."""
    frame = _probe_png(tmp_path, f"gflow-e2e-i2v-count2-{os.getpid()}.png")
    req = GenerateVideoRequest(
        prompt=_PROMPT,
        mode=Mode.I2V,
        aspect=Aspect.LANDSCAPE,
        count=2,
        start_image=frame,
    )
    media_id, entries = await _capture_aborted_i2v_submit(
        e2e_profile_dir, tmp_path, monkeypatch, install_log_capture, req
    )
    assert len(entries) == 2, entries
    for entry in entries:
        assert entry["media_id"] == media_id, entry
        assert entry["aspect"] == "16:9", entry
        assert "_i2v_" in entry["model_key"], entry
