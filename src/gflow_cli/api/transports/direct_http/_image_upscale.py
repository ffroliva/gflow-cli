# pyright: reportPrivateUsage=false
"""Direct image upscale on flow.google.com: one ``SPrCad`` POST, the image in its reply.

Measured at 2K over direct HTTP at 0 credits on two accounts (spike 2026-12-08,
``scripts/dev/spike_direct_image_upscale.py``): the payload the download menu sends,
``[media_id, 1, clientContext]``, with a reCAPTCHA token minted for ``IMAGE_GENERATION`` on a
project page. Without a token Flow refuses it as unusual activity.

4K and 8K (Ultra only) go the same way: resolution ``2`` and ``3``, the values Flow's own
bundle maps to ``4K`` and ``8K``; each was measured once on 2026-12-09 on one Ultra account.
Failures before the POST end ``NotSent`` (the retry loop then runs the download menu); a
failure after it is never resent.

An image upscale produces, and so spends, nothing until Flow answers with the image: a refusal
is ``charged: no`` and is raised outside the attempt, so the retry loop does not turn it into a
reconcile. A 4K or 8K refusal (or HTTP 4xx) and a gRPC 3 (INVALID_ARGUMENT) refusal go to the
download menu, which reads what the account offers; gRPC 8 (RESOURCE_EXHAUSTED) is a throttle.
At 2K any other failure after the send is a free rerun as well (``no`` / ``retry``); at 4K and
8K it keeps the retry loop's reconcile. The image's size is checked against the scale (#1894).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import structlog

from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.api.refusal import upscale_failure_outcome
from gflow_cli.api.submit_policy import DirectAttemptEnded, Indeterminate
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON
from gflow_cli.api.transports.direct_http._gateway import SubmitAttempt, _client, _post_request
from gflow_cli.api.transports.direct_http._session import _project_shell, _session_headers
from gflow_cli.api.transports.frame_builder import build_rpc_body
from gflow_cli.api.transports.migrated_upscale import (
    UPSCALE_RPCID,
    decode_upscaled_image,
    sprcad_image_b64,
)
from gflow_cli.errors import GFlowError, RateLimitError, UpscaleUnavailableError, WireFormatError
from gflow_cli.paths import image_dimensions

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import httpx
    from playwright.async_api import Page

    from gflow_cli.api.submit_policy import RecaptchaTokenSource, SubmitOutcome

log = structlog.get_logger(__name__)

_SPEC = (
    UPSCALE_RPCID,
    "IMAGE_GENERATION",
    "image upscale",
    "Flow may have answered this upscale before the error, so gflow did not resend it "
    "(a 2K upscale spends no credits; a 4K or 8K upscale may spend credits).",
)
#: Flow's image upscale resolution enum (its bundle maps 1 to "2K", 2 to "4K", 3 to "8K").
_RESOLUTION = {TargetResolution.RES_2K: 1, TargetResolution.RES_4K: 2, TargetResolution.RES_8K: 3}
#: Flow refused the request before upscaling anything, and the download menu decides.
IMAGE_REFUSED_BEFORE_UPSCALE = f"batchexecute:{UPSCALE_RPCID}"
#: Flow refused this image with a named reason; final (exit 22).
IMAGE_UPSCALE_REFUSED = f"batchexecute:{UPSCALE_RPCID}:refused"
#: Flow answered but its reply carried no image.
IMAGE_UPSCALE_NO_IMAGE = f"batchexecute:{UPSCALE_RPCID}:no_image"
#: Flow throttled the request (gRPC 8 or HTTP 429).
IMAGE_UPSCALE_THROTTLED = f"batchexecute:{UPSCALE_RPCID}:throttled"
#: The image's long edge does not match the scale asked for (#1894).
IMAGE_UPSCALE_WRONG_SIZE = f"batchexecute:{UPSCALE_RPCID}:size"
_INVALID_ARGUMENT = 3
_RESOURCE_EXHAUSTED = 8
#: gRPC INTERNAL / UNAVAILABLE: transient, whatever reason they name.
_TRANSIENT = frozenset({13, 14})
#: The shortest long edge accepted per scale: the measured 2K output of a 768x1376 image is
#: 1536x2752; a 2048x2048 image measured 4096x4096 at 4K and 8192x8192 at 8K (2026-12-09, one
#: account), so a result not clearly above the scale below it is refused.
_MIN_LONG_EDGE = {"2K": 2000, "4K": 3000, "8K": 6000}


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
    scale = resolution.label
    attempt = SubmitAttempt(_SPEC, profile_dir, tokens, on_before_submit=on_before_submit)
    try:
        async with _client(http_transport) as client, attempt:
            shell = await _project_shell(client, page, profile_dir, project_id)
            token = await attempt.mint()
            ctx: list[object] = [None, 22, None, None, None, project_id, None, None, None, None]
            ctx.append([token, 1])
            payload = [media_id, _RESOLUTION[resolution], ctx]
            body = build_rpc_body(UPSCALE_RPCID, payload, shell.at)
            headers = await _session_headers(page, profile_dir)
            request = _post_request(UPSCALE_RPCID, f"/project/{project_id}", shell, headers, body)
            reply = await attempt.send(client, request)
    except DirectAttemptEnded as ended:
        error = _ended_error(ended, media_id=media_id, scale=scale)
        if error is None:
            raise
        raise error from ended
    b64 = sprcad_image_b64(reply.text)
    if b64 is None:
        raise WireFormatError(
            detail="SPrCad returned no image",
            route=IMAGE_UPSCALE_NO_IMAGE,
            **upscale_failure_outcome(scale),
        )
    data = decode_upscaled_image(b64, scale)
    _check_size(data, scale)
    log.info(
        "direct.image_upscale",
        media_id=media_id,
        scale=scale,
        bytes=len(data),
        total_ms=int((time.perf_counter() - started) * 1000),
    )
    return data


def _ended_error(ended: DirectAttemptEnded, *, media_id: str, scale: str) -> GFlowError | None:
    """The error to raise for an ended attempt, or ``None`` to leave it to the retry loop."""
    refusal = _refusal(ended.outcome, media_id=media_id, scale=scale)
    if refusal is not None or scale != "2K" or not isinstance(ended.outcome, Indeterminate):
        return refusal
    if ended.error is None:  # pragma: no cover - the gateway attaches one past the send
        return None
    # A 2K upscale spends nothing, so whatever happened after the send, a rerun is free.
    ended.error.charged, ended.error.next_action, ended.error.retryable = "no", "retry", True
    return ended.error


def _check_size(data: bytes, scale: str) -> None:
    size = image_dimensions(data)
    if size is not None and max(size) >= _MIN_LONG_EDGE[scale]:
        return
    raise WireFormatError(
        detail=f"SPrCad returned a {size or 'unreadable'} image for a {scale} upscale",
        route=IMAGE_UPSCALE_WRONG_SIZE,
        **upscale_failure_outcome(scale),
    )


def _refusal(outcome: SubmitOutcome, *, media_id: str, scale: str) -> GFlowError | None:
    """The error for Flow answering ``SPrCad`` without upscaling anything, else ``None``.

    ``None`` leaves the outcome to the retry loop: nothing sent, unusual activity, and a reply
    that cannot be read (a timeout, HTTP 5xx, a bare error frame) after the send.
    """
    if not isinstance(outcome, Indeterminate) or outcome.status is None:
        return None
    if outcome.status == 429 or (outcome.status == 200 and outcome.code == _RESOURCE_EXHAUSTED):
        return RateLimitError(
            detail=f"Flow throttled the {scale} upscale of {media_id} ({outcome.cause})",
            status=429 if outcome.status == 429 else None,
            route=IMAGE_UPSCALE_THROTTLED,
            charged="no",
            remediation_hint="Flow is throttling this profile; wait a few minutes, then rerun it.",
        )
    route = _refused_route(outcome, outcome.status, ultra=scale != "2K")
    if route is None:
        return None
    return _unavailable(media_id, scale, ", ".join(outcome.reasons) or outcome.cause, route)


def _refused_route(outcome: Indeterminate, status: int, *, ultra: bool) -> str | None:
    """A 4K or 8K HTTP 4xx, or an error frame naming reasons (or gRPC 3): the menu decides at
    4K, 8K and on gRPC 3; a 2K refusal with a named reason is final. Unusual activity refuses the
    token, not the scale, and a transient code is no refusal: both are left to the caller."""
    if ultra and 400 <= status < 500:
        return IMAGE_REFUSED_BEFORE_UPSCALE
    invalid = outcome.code == _INVALID_ARGUMENT
    if status != 200 or not (outcome.reasons or invalid) or _not_a_refusal(outcome):
        return None
    return IMAGE_REFUSED_BEFORE_UPSCALE if ultra or invalid else IMAGE_UPSCALE_REFUSED


def _not_a_refusal(outcome: Indeterminate) -> bool:
    return UNUSUAL_ACTIVITY_REASON in outcome.reasons or outcome.code in _TRANSIENT


def _unavailable(media_id: str, scale: str, why: str, route: str) -> UpscaleUnavailableError:
    return UpscaleUnavailableError(
        detail=f"Flow refused the {scale} upscale of {media_id} ({why})",
        route=route,
        retryable=False,
        charged="no",
        remediation_hint=(
            f"Flow does not offer a {scale} upscale for this image. Check the image's download "
            "options in Google Flow."
        ),
    )
