# pyright: reportPrivateUsage=false
"""Direct image upscale on flow.google.com: one ``SPrCad`` POST, the image in its reply.

Measured at 2K over direct HTTP at 0 credits on two accounts (spike 2026-12-08,
``scripts/dev/spike_direct_image_upscale.py``): the payload the download menu sends,
``[media_id, 1, clientContext]``, with a reCAPTCHA token minted for ``IMAGE_GENERATION`` on a
project page. Without a token Flow refuses it as unusual activity.

4K goes the same way by decision, unmeasured (Ultra only): resolution ``2``, the value Flow's
own bundle maps to ``4K``. Failures before the POST end ``NotSent`` (the retry loop then runs
the download menu); a failure after it is never resent.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, cast

import structlog

from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.api.submit_policy import DirectAttemptEnded
from gflow_cli.api.transports.batchexecute import parse_frames
from gflow_cli.api.transports.direct_http._gateway import SubmitAttempt, _client, _post_request
from gflow_cli.api.transports.direct_http._session import _project_shell, _session_headers
from gflow_cli.api.transports.direct_http._upscale import _flow_refused
from gflow_cli.api.transports.frame_builder import build_rpc_body
from gflow_cli.api.transports.migrated_upscale import UPSCALE_RPCID, decode_upscaled_image
from gflow_cli.errors import UpscaleUnavailableError, WireFormatError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import httpx
    from playwright.async_api import Page

    from gflow_cli.api.submit_policy import RecaptchaTokenSource

log = structlog.get_logger(__name__)

_SPEC = (
    UPSCALE_RPCID,
    "IMAGE_GENERATION",
    "image upscale",
    "Flow may have answered this upscale before the error, so gflow did not resend it "
    "(a 2K upscale spends no credits; a 4K upscale may spend credits).",
)
#: Flow's image upscale resolution enum (its bundle maps 1 to "2K" and 2 to "4K").
_RESOLUTION = {TargetResolution.RES_2K: 1, TargetResolution.RES_4K: 2}
#: The ``route`` of Flow refusing the request itself, before it upscaled anything.
IMAGE_UPSCALE_REFUSED = f"batchexecute:{UPSCALE_RPCID}"


async def run_direct_image_upscale(
    *,
    tokens: RecaptchaTokenSource,
    page: Page,
    profile_dir: Path,
    project_id: str,
    media_id: str,
    resolution: TargetResolution,
    http_transport: httpx.AsyncBaseTransport | None = None,
    on_before_submit: Callable[[], None] | None = None,
) -> bytes:
    """One direct upscale of ``media_id``: mint, send ``SPrCad`` once, decode the image."""
    started = time.perf_counter()
    scale = "4K" if resolution is TargetResolution.RES_4K else "2K"
    attempt = SubmitAttempt(_SPEC, profile_dir, tokens, on_before_submit=on_before_submit)
    async with _client(http_transport) as client, attempt:
        shell = await _project_shell(client, page, profile_dir, project_id)
        token = await attempt.mint()
        ctx: list[object] = [None, 22, None, None, None, project_id, None, None, None, None]
        ctx.append([token, 1])
        body = build_rpc_body(UPSCALE_RPCID, [media_id, _RESOLUTION[resolution], ctx], shell.at)
        headers = await _session_headers(page, profile_dir)
        request = _post_request(UPSCALE_RPCID, f"/project/{project_id}", shell, headers, body)
        try:
            reply = await attempt.send(client, request)
        except DirectAttemptEnded as ended:
            if _flow_refused(ended.outcome, scale=scale.lower()):
                raise _unavailable(media_id, scale, ended.outcome.reasons) from ended
            raise
        data = decode_upscaled_image(_image_b64(reply.text), scale)
    log.info(
        "direct.image_upscale",
        media_id=media_id,
        scale=scale,
        bytes=len(data),
        total_ms=int((time.perf_counter() - started) * 1000),
    )
    return data


def _image_b64(text: str) -> str:
    """The base64 image at ``payload[1]`` of the ``SPrCad`` reply."""
    for rpcid, payload in parse_frames(text):
        if rpcid == UPSCALE_RPCID and isinstance(payload, list):
            items = cast("list[object]", payload)
            if len(items) >= 2 and isinstance(items[1], str) and items[1]:
                return items[1]
    raise WireFormatError(detail="SPrCad returned no image", route=IMAGE_UPSCALE_REFUSED)


def _unavailable(media_id: str, scale: str, reasons: tuple[str, ...]) -> UpscaleUnavailableError:
    return UpscaleUnavailableError(
        detail=f"Flow refused the {scale} upscale of {media_id} ({', '.join(reasons)})",
        route=IMAGE_UPSCALE_REFUSED,
        remediation_hint=(
            f"Flow does not offer a {scale} upscale for this image. Check the image's download "
            "options in Google Flow."
        ),
    )
