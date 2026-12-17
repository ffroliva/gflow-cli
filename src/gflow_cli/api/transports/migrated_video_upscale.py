"""Drive Flow's migrated ``flow.google.com`` editor to upscale/export generated videos.

Flow's video viewer download menu offers 270p (animated GIF), the original MP4 and, for
some models, an upscaled MP4. Measured 2026-10-07: 270p, 720p, 1080p and a disabled 4K.
Measured 2026-11-18 (#1338): a Veo 3.1 Fast clip still lists 1080p; Veo 3.1 Lite and
Quality clips list 270p and 720p only, an Omni 1.2 Flash clip 270p, 360p (original) and
720p (upscaled).
"""

from __future__ import annotations

import asyncio
import base64
import re
import struct
from typing import TYPE_CHECKING

import structlog

from gflow_cli.api.credit_cap import enforce_credit_cap, parse_credit_quote, resolve_max_credits
from gflow_cli.api.refusal import upscale_cost_note, upscale_failure_outcome, upscale_refusal
from gflow_cli.api.transports._mc_common import promo_dismissed
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON, rpc_errors
from gflow_cli.api.transports.migrated_recover import MIGRATED_CLIP_URL
from gflow_cli.api.transports.migrated_upscale import (
    DOWNLOAD_BUTTON_SELECTOR,
    click_or_drift,
    find_download_menu_item,
    install_capture_hooks,
    is_menu_item_disabled,
    offered_default_scale,
    open_tile_download_menu,
    restore_capture_hooks,
    settle_exception,
    wait_for_or_none,
)
from gflow_cli.config import get_settings
from gflow_cli.errors import (
    TransportTimeoutError,
    UpscaleUnavailableError,
    WireFormatError,
    nothing_submitted,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Awaitable, Callable, Iterator

    from playwright.async_api import Page, Response

log = structlog.get_logger(__name__)

#: Default MP4 export budget; slower 720p/1080p upscales on longer clips can exceed 120s.
_DEFAULT_TIMEOUT_S = 240.0
_CAPTURE_POLL_INTERVAL_S: float = 1.0
_MENU_ITEM = '[role="menuitem"]'
#: The first click waits up to ``_HYDRATION_POLLS * _HYDRATION_POLL_MS`` for the editor's data.
_HYDRATION_POLLS = 15
_HYDRATION_POLL_MS = 200
#: How long the first download click's menu may take before the click is repeated.
_MENU_GRACE_MS = 2_800
#: 4K video upscale on Flow Ultra measured ~97 s for a 4 s clip; longer 10-15 s clips need headroom.
_4K_TIMEOUT_S = 360.0
#: Flow renders the 270p GIF client-side, and the delay varies: measured 2026-10-07 the blob
#: arrived 40 s after the click once, a whole run took 104 s once, and one run outlasted the
#: 120 s MP4 budget. Five minutes covers what was seen with room to spare.
_GIF_TIMEOUT_S = 300.0


def export_timeout_s(scale_norm: str) -> float:
    """How long to wait for the exported file at ``scale_norm``."""
    if scale_norm == "4k":
        return _4K_TIMEOUT_S
    return _GIF_TIMEOUT_S if scale_norm == "270p" else _DEFAULT_TIMEOUT_S


VALID_VIDEO_SCALES = ("4k", "1080p", "720p", "270p")
#: With no scale asked for (#1344): 1080p, else 720p, else the 270p GIF, whichever Flow
#: lists enabled first. Never 4k, which bills credits (50 measured on Omni 1.2 Flash).
DEFAULT_VIDEO_SCALE = "1080p"
_DEFAULT_SCALES = (DEFAULT_VIDEO_SCALE, "720p", "270p")
_EXPORT_RPCIDS = ("p0UkFb", "jwpduf")
#: Serves an export Flow already rendered (no ``p0UkFb`` is sent, measured 2026-11-28). It
#: also answers the page's own polls, so only its refusal ends the export (#1570).
_STORED_EXPORT_RPCID = "as29s"
#: Minimum SHORT side of the exported track per MP4 scale. The short side is what
#: "1080p" / "4k" names in either orientation, and it is what tells the upscale apart
#: from the 720p original (1280x720) or 1080p (1920x1080).
_MIN_SHORT_SIDE = {"4k": 2160, "1080p": 1080, "720p": 720}
_CONTAINER_BOXES = (b"moov", b"trak")
_TKHD_V0_PAYLOAD = 84


def _iter_boxes(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """``(kind, body_start, box_end)`` of each box in ``data[start:end]``; stops at a bad one."""
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, pos)
        header = 8
        if size == 1 and pos + 16 <= end:
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            return
        yield kind, pos + header, pos + size
        pos += size


def _tkhd_dimensions(data: bytes, start: int, end: int) -> Iterator[tuple[int, int]]:
    """``(width, height)`` of every readable ``tkhd`` under the ``moov/trak`` containers."""
    for kind, body, box_end in _iter_boxes(data, start, end):
        if kind in _CONTAINER_BOXES:
            yield from _tkhd_dimensions(data, body, box_end)
        elif kind == b"tkhd" and box_end - body >= _TKHD_V0_PAYLOAD:
            w, h = struct.unpack_from(">II", data, box_end - 8)
            yield (w >> 16, h >> 16)


def mp4_track_dimensions(data: bytes) -> tuple[int, int] | None:
    """``(width, height)`` of the largest track in an MP4's ``moov/trak/tkhd`` boxes.

    tkhd ends with width and height as 16.16 fixed point in its last 8 bytes, for both
    version 0 and version 1 (version 1 only widens the leading time fields). Audio
    tracks carry 0x0, so the largest track is the video. ``None`` if none is readable.
    """
    return max(_tkhd_dimensions(data, 0, len(data)), key=lambda d: d[0] * d[1], default=None)


#: 4K video upscaling bills credits on click, so post-click errors must never invite a blind retry.
_4K_EXPORT_HINT = (
    "Check your Flow project and credit balance before re-running (4K video upscaling spends "
    "credits). If it keeps failing, file a bug at https://github.com/ffroliva/gflow-cli/issues."
)
_SCALE_TOKEN_RE = re.compile(r"(?<![0-9a-z])(?:4k|2160p)(?![0-9a-z])", re.IGNORECASE)


def _export_hint(scale: str) -> str:
    """The export finished but its bytes are not the file asked for (#1571)."""
    if scale == "4k":
        return _4K_EXPORT_HINT
    return (
        f"Re-run the export; {upscale_cost_note(scale)}. If it keeps failing, Flow changed how "
        "it delivers exports — file a bug at https://github.com/ffroliva/gflow-cli/issues."
    )


def _check_mp4_resolution(video_bytes: bytes, scale: str) -> None:
    """Refuse an MP4 smaller than ``scale`` — a preview or the 720p original."""
    dims = mp4_track_dimensions(video_bytes)
    hint = _export_hint(scale)
    if dims is None:
        raise WireFormatError(
            detail=f"{scale} export: could not read the MP4's track dimensions (no tkhd box)",
            route="video_upscale",
            remediation_hint=hint,
            **upscale_failure_outcome(scale),
        )
    if min(dims) < _MIN_SHORT_SIDE[scale]:
        raise WireFormatError(
            detail=(
                f"{scale} export returned a {dims[0]}x{dims[1]} MP4, smaller than {scale} "
                "(a preview or the original was captured, not the export)"
            ),
            route="video_upscale",
            remediation_hint=hint,
            **upscale_failure_outcome(scale),
        )


async def _wait_for_clip_hydrated(page: Page, clip_loaded: asyncio.Event) -> None:
    """Wait up to 3 s for the editor's first ``as29s`` reply (its body names no media id)."""
    for _ in range(_HYDRATION_POLLS):
        if clip_loaded.is_set():
            return
        await page.wait_for_timeout(_HYDRATION_POLL_MS)
    log.info("migrated_video_upscale.hydration_not_seen")


async def _open_download_menu(page: Page, *, project_id: str, media_id: str) -> None:
    """Open the clip's download menu: the clip editor first, the project grid second."""
    clip_loaded = asyncio.Event()

    def _on_clip_response(response: Response) -> None:
        if "as29s" in str(getattr(response, "url", "")):
            clip_loaded.set()

    page.on("response", _on_clip_response)
    try:
        await page.goto(
            MIGRATED_CLIP_URL.format(project_id=project_id, media_id=media_id),
            wait_until="domcontentloaded",
        )
        download_btn = await wait_for_or_none(page, DOWNLOAD_BUTTON_SELECTOR, 15_000)
        if download_btn:
            await _wait_for_clip_hydrated(page, clip_loaded)
            what = f"migrated video upscale: the clip editor's download button for {media_id}"
            await click_or_drift(download_btn, what=what, page=page, route="video_upscale")
            # Clicked again only if the menu is still absent: re-clicking the trigger of an
            # open menu closes it, so a menu that opens within the grace is not clicked again.
            if await wait_for_or_none(page, _MENU_ITEM, _MENU_GRACE_MS) is None:
                log.info("migrated_video_upscale.menu_click_retry", media_id=media_id)
                await click_or_drift(download_btn, what=what, page=page, route="video_upscale")
                if await wait_for_or_none(page, _MENU_ITEM, 2_000) is None:
                    log.info("migrated_video_upscale.menu_not_open", media_id=media_id)
                    return
            await page.wait_for_timeout(500)
            return
    finally:
        page.remove_listener("response", _on_clip_response)
    await open_tile_download_menu(
        page,
        project_id=project_id,
        media_id=media_id,
        tile_selector=f'img[data-media-id="{media_id}"], [data-media-id="{media_id}"]',
        tile_timeout_ms=15_000,
        kind="video",
        prefix="migrated video upscale",
        route="video_upscale",
    )


def _normalize_scale(scale: str) -> str:
    scale_norm = scale.strip().lower()
    if scale_norm not in VALID_VIDEO_SCALES:
        msg = f"Unsupported video upscale scale {scale!r}. Choose from {VALID_VIDEO_SCALES}"
        raise ValueError(msg)
    return scale_norm


def _unavailable_error(scale_norm: str) -> UpscaleUnavailableError:
    return UpscaleUnavailableError(
        detail=f"{scale_norm} video option is not available or disabled on this account.",
        route="video_upscale",
        status=403,
        remediation_hint=(
            f"{scale_norm} video export is disabled on your account plan. "
            "Check available options in Google Flow."
        ),
    )


def _export_refusal_listener(
    failed: asyncio.Future[None],
    scale_norm: str,
) -> Callable[[Response], Awaitable[None]]:
    """A response listener that fails ``failed`` on an export RPC refusal.

    An unreadable body is skipped, not treated as a failure: Chrome routinely evicts
    batchexecute bodies (``as29s`` polls) mid-export (#1014). An export that never arrives
    is still caught by the capture timeout. An ``as29s`` refusal ends the export too: it
    serves a stored render, and otherwise means the page itself is refused (#1570).
    """

    async def on_response(response: Response) -> None:
        if "batchexecute" not in response.url:
            return
        try:
            text = await response.text()
        except Exception as exc:  # noqa: BLE001 - evicted body (Network.getResponseBody)
            log.debug("migrated_video_upscale.body_unreadable", url=response.url, error=str(exc))
            return
        for err in rpc_errors(text):
            refused = UNUSUAL_ACTIVITY_REASON in err.reasons
            if refused and err.rpcid in (*_EXPORT_RPCIDS, _STORED_EXPORT_RPCID):
                settle_exception(
                    failed, upscale_refusal(rpcid=err.rpcid, code=err.code, scale=scale_norm)
                )
                return
            if err.rpcid in _EXPORT_RPCIDS:
                settle_exception(
                    failed,
                    WireFormatError(
                        detail=(
                            f"Video export RPC {err.rpcid} refused: code={err.code} "
                            f"reasons={err.reasons}"
                        ),
                        route="video_upscale",
                        remediation_hint=_export_hint(scale_norm),
                        **upscale_failure_outcome(scale_norm),
                    ),
                )

    return on_response


async def _await_capture(
    page: Page, failed: asyncio.Future[None], scale_norm: str, timeout_s: float
) -> str:
    """Poll the hooked blob until it lands, the export is refused, or ``timeout_s`` ends."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while loop.time() < deadline:
        if failed.done():
            await failed  # re-raises the export refusal / unreadable reply
        await asyncio.sleep(_CAPTURE_POLL_INTERVAL_S)
        b64_data: str | None = await page.evaluate("() => window._gflowCapturedBase64")
        if b64_data:
            return b64_data
    hint = (
        "Flow had not finished rendering the 4K upscale. Check your Flow project and balance "
        "before re-running (4K video upscaling spends credits)."
        if scale_norm == "4k"
        else f"Flow had not finished rendering the export. Re-run the command; "
        f"{upscale_cost_note(scale_norm)}. A GIF can take several minutes to render."
    )
    raise TransportTimeoutError(
        detail=f"Timed out waiting for {scale_norm} video stream from Flow after {timeout_s}s",
        route="video_upscale",
        remediation_hint=hint,
        **upscale_failure_outcome(scale_norm),
    )


def _bad_export(detail: str, scale_norm: str) -> WireFormatError:
    return WireFormatError(
        detail=detail,
        route="video_upscale",
        remediation_hint=_export_hint(scale_norm),
        **upscale_failure_outcome(scale_norm),
    )


def _decode_export(b64_data: str, scale_norm: str) -> bytes:
    """Decode the captured blob and refuse anything but a real export at ``scale_norm``."""
    try:
        video_bytes = base64.b64decode(b64_data, validate=True)
    except ValueError as exc:
        raise _bad_export("video upscale returned undecodable stream data", scale_norm) from exc
    if scale_norm == "270p":
        if not video_bytes.startswith(b"GIF8"):
            raise _bad_export("upscaled output is not a valid GIF", scale_norm)
        return video_bytes
    if len(video_bytes) < 8 or video_bytes[4:8] != b"ftyp":
        raise _bad_export("upscaled output is not a valid MP4", scale_norm)
    _check_mp4_resolution(video_bytes, scale_norm)
    return video_bytes


async def upscale_video_migrated(
    page: Page,
    *,
    project_id: str,
    media_id: str,
    scale: str | None = DEFAULT_VIDEO_SCALE,
    timeout_s: float | None = None,
    max_credits: int | None = None,
    on_scale: Callable[[str], None] | None = None,
    default_scales: tuple[str, ...] | None = None,
) -> bytes:
    """Upscale/export a video on the migrated ``flow.google.com`` frontend.

    Opens the clip's download menu, clicks the requested quality option (4k, 1080p, 720p,
    or 270p), and captures the rendered blob. An MP4 is checked to really be at least
    the requested resolution (``tkhd``), so a preview or the 720p original is refused.

    ``scale=None`` exports 1080p, else 720p, else the 270p GIF, the first the menu lists
    enabled (#1344), never 4k; ``default_scales`` narrows that order (#1911: 720p or 270p
    after two refused direct 1080p attempts). ``on_scale`` receives the scale exported,
    before the click.

    Returns:
        Raw video (MP4 or GIF) bytes.
    """
    scale_norm = None if scale is None else _normalize_scale(scale)
    async with promo_dismissed(page):  # #1557: the promo can cover the menu
        with nothing_submitted():  # #1320: the menu click below is the first send
            log.info(
                "migrated_video_upscale.navigate",
                project_id=project_id,
                media_id=media_id,
                scale=scale_norm or "default",
            )
            await _open_download_menu(page, project_id=project_id, media_id=media_id)
            if scale_norm is None:
                scale_norm = await offered_default_scale(
                    page, default_scales or _DEFAULT_SCALES, route="video_upscale"
                )
            if on_scale is not None:
                on_scale(scale_norm)

            btn_target = await find_download_menu_item(
                page, scale_norm, route="video_upscale", accepted=VALID_VIDEO_SCALES
            )
            if await is_menu_item_disabled(btn_target):
                raise _unavailable_error(scale_norm)
            if scale_norm == "4k":
                cap = resolve_max_credits(max_credits, get_settings().max_credits)
                if cap is not None:
                    raw_text = btn_target.inner_text
                    label = await raw_text() if callable(raw_text) else str(raw_text)
                    quoted = parse_credit_quote(_SCALE_TOKEN_RE.sub("", label))
                    enforce_credit_cap(quoted=quoted, max_credits=cap, route="video_upscale")

        failed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        on_response = _export_refusal_listener(failed, scale_norm)
        try:
            page.on("response", on_response)
            await install_capture_hooks(page, "gif" if scale_norm == "270p" else "video")
            await btn_target.click()
            budget = timeout_s if timeout_s is not None else export_timeout_s(scale_norm)
            b64_data = await _await_capture(page, failed, scale_norm, budget)
            video_bytes = _decode_export(b64_data, scale_norm)
            log.info(
                "migrated_video_upscale.completed",
                media_id=media_id,
                scale=scale_norm,
                bytes=len(video_bytes),
            )
            return video_bytes
        finally:
            page.remove_listener("response", on_response)
            if not failed.done():
                failed.cancel()
            elif not failed.cancelled():
                failed.exception()  # mark retrieved: a late refusal after a capture is moot
            await restore_capture_hooks(page)
