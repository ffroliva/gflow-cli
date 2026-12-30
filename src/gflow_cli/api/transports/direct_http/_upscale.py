# pyright: reportPrivateUsage=false
"""Direct video upscale on flow.google.com: one route, three request shapes.

Measured over direct HTTP at 0 credits (spike 2026-12-07-direct-video-upscale-scales):

* 1080p, and 720p of a clip below 720p: ``p0UkFb`` with the scale's upsampler key, then the
  ``jwpduf`` poll of the derived record (``<wf>_upsampled``, ``<wf>_720p_upsampled``), the
  ``as29s`` read, the download and the dimension check. Only this shape mints a token.
* 720p of a 720p clip: the original, ``as29s`` and a GET; no token, no submit.
* 270p GIF: ``QZasKb``, whose reply is the whole GIF in base64; no token, no submit.

4K goes the ``p0UkFb`` way by decision, unmeasured (it bills about 50 credits on Ultra):
key ``veo_3_1_upsampler_4k`` from Flow's model catalog and the record id Flow's reply names.

Every read before the submit ends ``NotSent`` on failure, so the retry loop runs the
download menu instead. The derived record is read first and an existing one is polled, not
resubmitted. A failure after the POST is ``Indeterminate`` and is never resent, except Flow
refusing the item by name, which is raised as exit 22, not charged (nothing was accepted).
As on the image upscale, a throttle (gRPC 8, HTTP 429) is a rate limit, not charged, and a
transient gRPC 13/14 below 4K is a free retry.

The token-free reads also answer with no browser at all (spike 2026-12-08): the profile's
stored cookies and the shell's ``at`` (:func:`flow_wire.read_text`). :func:`browserless_upscale`
tries them before any launch. :func:`listed_source_row` reads a clip's current workflow and
aspect from the project's ``Zzl0ze`` listing, which win over a catalog row they do not
confirm: the row may lack them or predate an extension (#1900).
"""

from __future__ import annotations

import re
import time
import uuid
from typing import TYPE_CHECKING, Any, NamedTuple, TypeGuard, cast

import structlog

from gflow_cli.api import flow_wire
from gflow_cli.api.generation_route import (
    UNROUTABLE,
    Route,
    catalog_workflow_id,
    upscale_aspect_slot,
)
from gflow_cli.api.submit_policy import DirectAttemptEnded, Indeterminate, not_sent
from gflow_cli.api.transports._mc_common import LISTING_RPC
from gflow_cli.api.transports.batchexecute import (
    UNUSUAL_ACTIVITY_REASON,
    GenerationRecord,
    _at,
    current_workflow,
    find_record,
    parse_frames,
)
from gflow_cli.api.transports.direct_http._gateway import SubmitAttempt, _client, _post_request
from gflow_cli.api.transports.direct_http._parse import existing_record
from gflow_cli.api.transports.direct_http._route import upscale_route
from gflow_cli.api.transports.direct_http._session import _project_shell, _session_headers
from gflow_cli.api.transports.direct_http._video import POLL_INTERVAL_S, _fetch_clip, _poll, _reader
from gflow_cli.api.transports.frame_builder import build_rpc_body
from gflow_cli.api.transports.migrated_video_upscale import (
    _check_mp4_resolution,
    _decode_export,
    mp4_track_dimensions,
)
from gflow_cli.errors import (
    GFlowError,
    RateLimitError,
    UpscaleUnavailableError,
    WireFormatError,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    import httpx
    from playwright.async_api import Page

    from gflow_cli.api.submit_policy import RecaptchaTokenSource, SubmitOutcome

log = structlog.get_logger(__name__)

_RECONCILE_HINT = (
    "Flow may have accepted this upscale before the error, so gflow did not resend it. "
    "Check the clip in Flow for the export before running the command again "
    "(a 1080p or 720p upscale spends no credits; a 4K upscale spends credits)."
)
_P0UKFB = ("p0UkFb", "VIDEO_GENERATION", "upscale submit", _RECONCILE_HINT)
_INVALID_ARGUMENT = 3
_RESOURCE_EXHAUSTED = 8
#: gRPC INTERNAL / UNAVAILABLE: transient, whatever reason they name.
_TRANSIENT = frozenset({13, 14})
#: Flow throttled the ``p0UkFb`` submit (gRPC 8 or HTTP 429).
UPSCALE_THROTTLED = "batchexecute:p0UkFb:throttled"
#: The ``route`` of Flow refusing the ``p0UkFb`` submit itself: nothing was accepted or
#: rendered. A failed derived record (Flow accepted, then failed) names ``jwpduf``.
REFUSED_BEFORE_RENDER = "batchexecute:p0UkFb"
#: The derived record's poll budget, in seconds.
_POLL_TIMEOUT_S = 600.0
#: The 270p GIF read: ``[null, <workflow id>]``, answered with the GIF in base64.
GIF_EXPORT_RPC = "QZasKb"
#: The short side below which a 720p request is Flow's upscale rather than the original.
_ORIGINAL_720P = 720
#: A ``Zzl0ze`` record's model item carries the ``p0UkFb`` aspect slot at ``[5][6][1][0][4]``
#: (92/92 clips, two accounts, spike 2026-12-08). Flow offers no square video, so only these.
#: The video model keys a listing carries there (live, 2026-12-08): Veo, Omni 1.2 Flash
#: (``macaron_cookie_*``), an extension (``models/omni_*``) and an upscale (``omni_*``).
_VIDEO_MODEL_PREFIXES = ("veo_", "omni_", "models/omni_", "macaron_cookie_")
_LISTED_ASPECTS = {2: "16:9", 1: "9:16"}


class _Export(NamedTuple):
    """One ``p0UkFb`` scale: the upsampler key, ``item[6]``, the derived record's suffix."""

    key: str
    slot6: int
    suffix: str


_EXPORTS = {
    "1080p": _Export("veo_3_1_upsampler_1080p", 2, "_upsampled"),
    "720p": _Export("omni_upsampler_360p", 1, "_720p_upsampled"),
    # By decision, unmeasured: the suffix is a guess; the id Flow's reply names wins.
    "4k": _Export("veo_3_1_upsampler_4k", 2, "_4k_upsampled"),
}


class UpscaleSource(NamedTuple):
    """A catalogued clip: its media id, workflow id, the scale and its aspect slot."""

    media_id: str
    workflow_id: str
    scale: str
    aspect_slot: int


def upscale_source(
    media_id: str, scale: str, catalog_row: dict[str, Any] | None
) -> UpscaleSource | None:
    """The source for a direct upscale, or ``None`` for the menu path.

    :func:`upscale_route` decides from the local catalog row alone (no network read).
    """
    if upscale_route(scale, catalog_row) is not Route.DIRECT:
        return None
    workflow_id = catalog_workflow_id(catalog_row)
    slot = upscale_aspect_slot(catalog_row)
    if workflow_id is None or slot is None:  # pragma: no cover - the route requires both
        return None
    return UpscaleSource(media_id, workflow_id, scale, slot)


async def run_direct_upscale(
    *,
    tokens: RecaptchaTokenSource,
    page: Page,
    profile_dir: Path,
    project_id: str,
    source: UpscaleSource,
    poll_interval_s: float,
    http_transport: httpx.AsyncBaseTransport | None = None,
    on_before_submit: Callable[[], None] | None = None,
) -> bytes:
    """One direct upscale at ``source.scale``: a token-free read where one serves the file,
    else read the derived record, submit once if absent, poll, download, check."""
    started = time.perf_counter()
    attempt = SubmitAttempt(_P0UKFB, profile_dir, tokens, on_before_submit=on_before_submit)
    try:
        async with _client(http_transport) as client, attempt:
            shell = await _project_shell(client, page, profile_dir, project_id)
            read = _reader(client, page, profile_dir, shell, f"/project/{project_id}")
            try:
                data, existing = await _before_submit(client, read, source, project_id)
            except DirectAttemptEnded:
                raise
            except Exception as exc:  # a read failed before anything billed was sent
                raise not_sent(f"upscale_read:{type(exc).__name__}") from exc
            if data is None:
                derived = _expected_id(source)
                if existing is None:
                    token = await attempt.mint()
                    body = build_rpc_body("p0UkFb", _payload(source, project_id, token), shell.at)
                    headers = await _session_headers(page, profile_dir)
                    edit_path = f"/project/{project_id}/edit/{source.media_id}"
                    request = _post_request("p0UkFb", edit_path, shell, headers, body)
                    reply = await _send(attempt, client, request, source)
                    if source.scale == "4k":  # unmeasured suffix: read the id Flow's reply names
                        derived = _derived_id(reply.text, source.workflow_id) or derived
                    log.info("direct.upscale_post", media_id=source.media_id, derived=derived)
                record = await _poll(read, derived, _POLL_TIMEOUT_S, poll_interval_s)
                if not record.is_done:
                    raise _unavailable(source, record.failure_message, route="batchexecute:jwpduf")
                data = await _fetch_clip(client, read, record)
                _check_mp4_resolution(data, source.scale)
    except DirectAttemptEnded as ended:
        # Flow refused the item before rendering anything: raised outside the attempt, as the
        # image upscale's refusal is, so the retry loop does not turn it into a reconcile (#559).
        refused = ended.error
        if isinstance(refused, UpscaleUnavailableError) and refused.route == REFUSED_BEFORE_RENDER:
            raise refused from ended
        error = _throttled_or_transient(ended, source)
        if error is None:
            raise
        raise error from ended
    log.info(
        "direct.upscale",
        media_id=source.media_id,
        workflow_id=source.workflow_id,
        scale=source.scale,
        bytes=len(data),
        total_ms=int((time.perf_counter() - started) * 1000),
    )
    return data


def listed_source_row(payload: object, media_id: str) -> dict[str, str] | None:
    """The workflow id and aspect a ``Zzl0ze`` listing gives ``media_id``, as a catalog-shaped
    row marked ``source: listing``, or ``None`` when the clip is not listed. A listed clip that
    is not a video (its model key, :data:`_VIDEO_MODEL_PREFIXES`) or whose aspect slot is
    unmeasured gives its current workflow marked ``source: unroutable``: no route sends it
    direct, so a catalog row naming an older workflow is never used (#1900)."""
    workflow_id = current_workflow(payload, media_id)
    if workflow_id is None:
        return None
    record = find_record(payload, (0, workflow_id))
    model, slot = _at(record, 5, 6, 1, 0, 0), _at(record, 5, 6, 1, 0, 4)
    video = isinstance(model, str) and model.startswith(_VIDEO_MODEL_PREFIXES)
    aspect = _LISTED_ASPECTS.get(slot) if type(slot) is int and video else None
    if aspect is None:
        return {"workflow_id": workflow_id, "source": UNROUTABLE}
    return {"workflow_id": workflow_id, "aspect": aspect, "source": "listing"}


async def read_listed_row(
    profile_dir: Path, project_id: str, media_id: str
) -> dict[str, str] | None:
    """:func:`listed_source_row` from the project's ``Zzl0ze`` listing, read with no browser:
    a workflow id and aspect, or a workflow id marked ``source: unroutable``; ``None`` when
    the read fails (a throttle included) or the listing does not name the clip."""
    try:
        text = await flow_wire.read_text(
            profile_dir, LISTING_RPC, [f"projects/{project_id}", None, None, None, [1]]
        )
        payload = next((p for rpcid, p in parse_frames(text) if rpcid == LISTING_RPC), None)
        return listed_source_row(payload, media_id)
    except Exception as exc:  # noqa: BLE001 - an unread listing (a throttle too) leaves the menu
        log.info("direct.upscale_listing_unread", cause=type(exc).__name__)
        return None


async def browserless_upscale(
    profile_dir: Path,
    source: UpscaleSource,
    project_id: str,
    *,
    http_transport: httpx.AsyncBaseTransport | None = None,
    poll_existing: bool = False,
) -> bytes | None:
    """Return a token-free export or hand off to the browser with ``None``.

    Where only the menu could take over, finish a known export here. A menu click
    could start a second export instead of polling the one Flow already acknowledged.
    """

    async def read(rpcid: str, payload: object) -> str:
        return await flow_wire.read_text(profile_dir, rpcid, cast("list[Any]", payload))

    poll_existing = poll_existing and source.scale in ("720p", "1080p")
    existing = None
    try:
        async with _client(http_transport) as client:
            data, existing = await _before_submit(client, read, source, project_id)
            if existing is not None and (existing.is_done or poll_existing):
                data = await _read_existing_export(client, read, source, existing)
            elif existing is not None:  # running: the direct browser path polls it
                log.info("direct.upscale_browserless_running", media_id=source.media_id)
    except Exception as exc:
        if poll_existing and existing is not None:
            if isinstance(exc, GFlowError):
                exc.charged = "no"
                raise
            raise WireFormatError(
                detail=f"Could not read the existing {source.scale} export. No new export started.",
                route="video.upscale",
                charged="no",
                next_action="none",
                remediation_hint="Check the existing export in Flow.",
            ) from None
        log.info("direct.upscale_browserless_unavailable", cause=type(exc).__name__)
        return None
    if data is not None:
        log.info(
            "direct.upscale_browserless",
            media_id=source.media_id,
            workflow_id=source.workflow_id,
            scale=source.scale,
        )
    return data


async def _read_existing_export(
    client: httpx.AsyncClient,
    read: Callable[[str, object], Awaitable[str]],
    source: UpscaleSource,
    record: GenerationRecord,
) -> bytes:
    if not record.is_done:
        record = await _poll(read, _expected_id(source), _POLL_TIMEOUT_S, POLL_INTERVAL_S)
        if not record.is_done:
            raise _unavailable(source, record.failure_message, route="batchexecute:jwpduf")
    data = await _fetch_clip(client, read, record)
    _check_mp4_resolution(data, source.scale)
    return data


async def _before_submit(
    client: httpx.AsyncClient,
    read: Callable[[str, object], Awaitable[str]],
    source: UpscaleSource,
    project_id: str,
) -> tuple[bytes | None, GenerationRecord | None]:
    """The file when a token-free read serves it; else the derived record when it exists and
    has not failed (a failed export is submitted again; a done or running one never is)."""
    if source.scale == "270p":
        return _gif(await read(GIF_EXPORT_RPC, [None, source.workflow_id])), None
    if source.scale == "720p":
        clip = GenerationRecord(source.workflow_id, project_id, source.media_id, None)
        original = await _fetch_clip(client, read, clip)
        dims = mp4_track_dimensions(original)
        if dims is None:
            raise WireFormatError(detail="720p: the original's size is unreadable", route="as29s")
        if min(dims) >= _ORIGINAL_720P:
            return original, None
        # shortcut: below 720p the browser path downloads this original again (one extra
        # clip-sized GET, 0 credits); pass it through if that ever costs real time.
    derived = _expected_id(source)
    text = await read("jwpduf", [None, None, [[derived]]])
    record = existing_record(text, "jwpduf", derived)
    return None, None if record is None or record.is_failed else record


def _expected_id(source: UpscaleSource) -> str:
    return f"{source.workflow_id}{_EXPORTS[source.scale].suffix}"


async def _send(
    attempt: SubmitAttempt, client: httpx.AsyncClient, request: httpx.Request, source: UpscaleSource
) -> httpx.Response:
    """Send ``p0UkFb`` once; Flow refusing the item itself is exit 22 (nothing accepted)."""
    try:
        return await attempt.send(client, request)
    except DirectAttemptEnded as ended:
        if _flow_refused(ended.outcome, scale=source.scale):
            why = f"{', '.join(ended.outcome.reasons)}, gRPC {ended.outcome.code}"
            raise _unavailable(source, why, route=REFUSED_BEFORE_RENDER) from ended
        raise


def _gif(text: str) -> bytes:
    """The GIF in a ``QZasKb`` reply: one base64 string, checked for the ``GIF8`` header."""
    for rpcid, payload in parse_frames(text):
        if rpcid == GIF_EXPORT_RPC and isinstance(payload, list) and payload:
            first: object = payload[0]  # pyright: ignore[reportUnknownVariableType]
            if isinstance(first, str):
                return _decode_export(first, "270p")
    raise WireFormatError(detail="QZasKb returned no GIF", route="batchexecute:QZasKb")


def _derived_id(text: str, workflow_id: str) -> str | None:
    """The derived record id ``p0UkFb``'s reply names (``<wf>[_<tag>]_upsampled``), if any."""
    pattern = re.compile(rf"{re.escape(workflow_id)}(?:_[a-z0-9]+)?_upsampled")
    for _, payload in parse_frames(text):
        found = pattern.search(str(payload))
        if found is not None:
            return found.group(0)
    return None


def _payload(source: UpscaleSource, project_id: str, token: str) -> list[object]:
    """``[[item], ctx, [batch]]``; the item's 32 slots as the spike captured them."""
    export = _EXPORTS[source.scale]
    item: list[object] = [None] * 32
    item[0] = [None, source.workflow_id]
    item[2] = source.aspect_slot
    item[4] = [None, source.media_id, None, None, str(uuid.uuid4()).upper()]
    item[6] = export.slot6
    item[31] = export.key
    ctx: list[object] = [None, 22, None, None, None, project_id, None, None, None, None]
    ctx.append([token, 1])
    return [[item], ctx, [str(uuid.uuid4()).upper()]]


def _flow_refused(outcome: SubmitOutcome, *, scale: str) -> TypeGuard[Indeterminate]:
    """HTTP 200 with Flow's error frame for ``p0UkFb`` naming reasons: Flow answered and
    refused this item. Not ``UNUSUAL_ACTIVITY``, nor gRPC 3 (INVALID_ARGUMENT, our request)
    except at 4K, whose unmeasured item Flow may reject as invalid: the menu then decides."""
    return (
        isinstance(outcome, Indeterminate)
        and outcome.status == 200
        and bool(outcome.reasons)
        and (outcome.code != _INVALID_ARGUMENT or scale == "4k")
        and not _throttled(outcome)
        and outcome.code not in _TRANSIENT
        and UNUSUAL_ACTIVITY_REASON not in outcome.reasons
    )


def _throttled_or_transient(ended: DirectAttemptEnded, source: UpscaleSource) -> GFlowError | None:
    """As the image upscale: gRPC 8 or HTTP 429 is Flow's throttle (nothing accepted, all
    scales); gRPC 13/14 is transient, a free rerun below 4K (a rerun polls any record Flow
    made). ``None`` leaves the rest, a transient 4K included, to the retry loop."""
    outcome = ended.outcome
    if not isinstance(outcome, Indeterminate):
        return None
    if _throttled(outcome):
        return RateLimitError(
            detail=f"Flow throttled the {source.scale} upscale of {source.media_id} "
            f"({outcome.cause})",
            status=429 if outcome.status == 429 else None,
            route=UPSCALE_THROTTLED,
            charged="no",
            remediation_hint="Flow is throttling this profile; wait a few minutes, then rerun it.",
        )
    transient = outcome.status == 200 and outcome.code in _TRANSIENT
    if not transient or source.scale == "4k" or ended.error is None:
        return None
    ended.error.charged, ended.error.next_action, ended.error.retryable = "no", "retry", True
    ended.error.remediation = (
        f"Flow failed transiently; a {source.scale} upscale spends no credits, so rerun it."
    )
    return ended.error


def _throttled(outcome: Indeterminate) -> bool:
    """HTTP 429, or gRPC 8 that is not a credit shortfall (waiting does not fix that one)."""
    if outcome.status == 429:
        return True
    shortfall = any("INSUFFICIENT_CREDITS" in reason for reason in outcome.reasons)
    return outcome.status == 200 and outcome.code == _RESOURCE_EXHAUSTED and not shortfall


def _unavailable(source: UpscaleSource, why: str | None, *, route: str) -> UpscaleUnavailableError:
    scale, why = source.scale, why or "no reason given"
    return UpscaleUnavailableError(
        detail=f"Flow refused the {scale} upscale of {source.media_id} ({why})",
        route=route,
        remediation_hint=(
            f"Flow does not offer a {scale} upscale for this clip. Check the clip's download "
            "options in Google Flow."
        ),
    )
