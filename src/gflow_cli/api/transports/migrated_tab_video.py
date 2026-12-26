# pyright: reportPrivateUsage=false
"""One image-to-video clip from an existing signed-in Flow tab, every request sent by the tab.

The direct-HTTP video path's frames, poll and parsers, sent by the page itself rather than
from Python: ``maseQ`` uploads the start frame, ``eb1hJf`` submits once, ``jwpduf`` polls and
``as29s`` names the mp4, which the browser itself downloads.
"""

from __future__ import annotations

import base64
import secrets
import uuid
from typing import TYPE_CHECKING, Any, cast

from gflow_cli.api.generation_route import video_target
from gflow_cli.api.submit_policy import DirectAttemptEnded
from gflow_cli.api.transports._mc_common import _first_uuid
from gflow_cli.api.transports._ui_common import _is_allowed_download_host
from gflow_cli.api.transports.direct_http._images import _UPLOAD_MIME
from gflow_cli.api.transports.direct_http._mint import _mint
from gflow_cli.api.transports.direct_http._parse import original_video_url
from gflow_cli.api.transports.direct_http._video import _poll, _submitted
from gflow_cli.api.transports.frame_builder import (
    build_i2v_body,
    build_maseq_body,
    build_rpc_body,
    centred_crop,
)
from gflow_cli.api.transports.migrated_image_layers import _post_rpc_in_page, _wiz_tokens
from gflow_cli.api.video import GenerateVideoRequest, Mode
from gflow_cli.paths import extension_from_magic, image_dimensions, jpeg_exif_orientation

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.async_api import Page


AFTER_SEND = "Flow may have used video credits; check the project before running again."
_POLL_INTERVAL_S = 10.0
_DOWNLOAD_MS = 120_000
# Same-origin inside the clip's own tab, so no CORS; the browser's network and proxy.
_FETCH_SELF_JS = """async () => {
  const r = await fetch(location.href, {credentials: 'omit'});
  if (!r.ok) return {status: r.status};
  const b = new Uint8Array(await r.arrayBuffer());
  let s = '';
  for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode(...b.subarray(i, i + 0x8000));
  return {status: r.status, data: btoa(s)};
}"""


def _not_sent(exc: DirectAttemptEnded) -> ValueError:
    reason = getattr(exc.outcome, "reason", "") or type(exc.outcome).__name__
    return ValueError(f"Could not prepare the request in the tab ({reason}); nothing was sent.")


async def download_clip(page: Page, url: str) -> bytes:
    """Open the clip in a short-lived tab of the same browser and read it from there."""
    if not _is_allowed_download_host(url):
        raise ValueError(f"Refusing clip download from an unexpected host. {AFTER_SEND}")
    tab = await page.context.new_page()
    try:
        await tab.goto(url, wait_until="commit", timeout=_DOWNLOAD_MS)
        if not _is_allowed_download_host(tab.url):
            raise ValueError(f"The clip download left Google's hosts. {AFTER_SEND}")
        raw: Any = await tab.evaluate(_FETCH_SELF_JS)
    finally:
        await tab.close()
    got = cast("dict[str, object]", raw) if isinstance(raw, dict) else {}
    encoded = got.get("data")
    if not isinstance(encoded, str):
        raise ValueError(f"Clip download answered HTTP {got.get('status')}. {AFTER_SEND}")
    data = base64.b64decode(encoded)
    if data[4:8] != b"ftyp":
        raise ValueError(f"Downloaded file is not an mp4 video. {AFTER_SEND}")
    return data


async def _upload_frame(page: Page, project_id: str, path: Path, data: bytes) -> str:
    """Store the start frame with ``maseQ``; an upload is never billed."""
    try:
        token = await _mint(page, project_id, "UPLOAD_IMAGE")
        tokens = await _wiz_tokens(page)
    except DirectAttemptEnded as exc:
        raise _not_sent(exc) from exc
    body = build_maseq_body(
        project_id=project_id,
        recaptcha_token=token,
        at_token=tokens["at"],
        image_bytes=data,
        mime=_UPLOAD_MIME[extension_from_magic(data[:12]) or ".png"],
        display_name=f"{path.stem}-{secrets.token_hex(4)}{path.suffix}",
        request_ids=(str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper()),
    )
    text = await _post_rpc_in_page(
        page, rpcid="maseQ", project_id=project_id, tokens=tokens, body=body
    )
    media_id = _first_uuid(text)
    if media_id is None:
        raise ValueError("Flow stored no start frame; no video was requested.")
    return media_id


async def submit_video(
    page: Page, project_id: str, prompt: str, frame: Path, poll_timeout_s: float
) -> bytes:
    """Upload ``frame``, send ``eb1hJf`` once, wait for the clip, and return its mp4 bytes."""
    request = GenerateVideoRequest(prompt=prompt, mode=Mode.I2V, start_image=frame)
    target = video_target(request)
    if target is None:  # pragma: no cover - the default i2v tuple is measured
        raise ValueError("This video shape has no measured request; nothing was sent.")
    data = frame.read_bytes()
    size = image_dimensions(data)
    if size is None or jpeg_exif_orientation(data) >= 5:
        raise ValueError("Unreadable or rotated start frame; nothing was sent.")
    start_media_id = await _upload_frame(page, project_id, frame, data)
    try:
        token = await _mint(page, project_id, "VIDEO_GENERATION")
        tokens = await _wiz_tokens(page)
    except DirectAttemptEnded as exc:
        raise _not_sent(exc) from exc
    body = build_i2v_body(
        prompt=request.prompt,
        wire_key=target.wire_key,
        aspect_slot=target.aspect_slot,
        start_media_id=start_media_id,
        crop=centred_crop(*size, aspect_slot=target.aspect_slot),
        project_id=project_id,
        recaptcha_token=token,
        at_token=tokens["at"],
        request_ids=(str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper()),
        batch_id=str(uuid.uuid4()).upper(),
    )

    async def read(rpcid: str, payload: object) -> str:
        return await _post_rpc_in_page(
            page,
            rpcid=rpcid,
            project_id=project_id,
            tokens=tokens,
            body=build_rpc_body(rpcid, payload, tokens["at"]),
        )

    # From here on the submit may have reached Flow: every failure says credits may be used,
    # and nothing is resent.
    try:
        text = await _post_rpc_in_page(
            page, rpcid="eb1hJf", project_id=project_id, tokens=tokens, body=body
        )
        submitted = _submitted("eb1hJf", text)
        if not submitted.workflow_id:
            raise ValueError("Flow answered the video request without a workflow id.")
        record = await _poll(read, submitted.workflow_id, poll_timeout_s, _POLL_INTERVAL_S)
        if not record.is_done:
            raise ValueError(f"Flow reported the clip failed: {record.failure_message}")
        url = original_video_url(await read("as29s", [record.workflow_id]), record.workflow_id)
        if url is None:
            raise ValueError("Flow named no mp4 for the finished clip.")
        return await download_clip(page, url)
    except Exception as exc:
        message = str(exc)
        raise ValueError(message if AFTER_SEND in message else f"{message} {AFTER_SEND}") from exc
