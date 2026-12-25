"""Generation surface: images and videos, the reCAPTCHA mint, status polling, downloads, credits.

Split out of ``client.py`` (#1249); ``FlowApiClient`` composes it. Method
bodies are unchanged.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from dataclasses import replace as _dataclass_replace
from datetime import date
from typing import TYPE_CHECKING, Any, TypeVar, cast
from urllib.parse import urlsplit, urlunsplit

import structlog

from gflow_cli import telemetry
from gflow_cli.api import routes
from gflow_cli.api._engine import (
    mint_evaluate_kwargs,
    retryable_engine_errors,
)
from gflow_cli.api.dto import (
    CreditsInfo,
    GeneratedImage,
    GenerationCheckpoint,
    GenerationCheckpointObserver,
)
from gflow_cli.api.image import IMAGES_MISSING_HINT, MODEL_LABELS
from gflow_cli.api.model_catalog import warn_if_retiring
from gflow_cli.api.recaptcha import TokenMinter
from gflow_cli.api.submit_policy import mark_possibly_billed
from gflow_cli.api.transports import EXPERIMENTAL_TRANSPORTS
from gflow_cli.api.transports._common import (
    raise_if_migrated,
)
from gflow_cli.api.transports.base import (
    VideoCapableTransport,
    VideoEditCapableTransport,
)
from gflow_cli.api.video import (
    VideoResult,
    VideoStatus,
    parse_video_status,
)
from gflow_cli.errors import (
    CONTENT_SAFETY_REASONS,
    ConfigurationError,
    ContentPolicyError,
    FlowApiError,
    FlowHostMigratedError,
    GFlowError,
    ModelQuotaReachedError,
    NetworkError,
    TransportTimeoutError,
    WireFormatError,
)
from gflow_cli.paths import adjust_key_extension, ensure_output_parent, looks_like_video
from gflow_cli.profile_store import PROFILE_DIR_PREFIX
from gflow_cli.redaction import download_host
from gflow_cli.services.image_usage import quota_reset_estimate
from gflow_cli.services.model_catalog import resolve_local_catalog
from gflow_cli.storage import AnyPath, is_cloud_path, storage_path, write_asset_async

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator
    from pathlib import Path

    from _typeshed import DataclassInstance

    from gflow_cli.api._flow_retry import DirectImages, RetryHost
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.base import FlowTransportStrategy
    from gflow_cli.api.transports.direct_http import DirectHttpTransport
    from gflow_cli.api.video import (
        EditVideoRequest,
        GenerateVideoRequest,
        VideoStarted,
        VideoStartedCallback,
    )


from gflow_cli.api._flow_retry import run_with_retry
from gflow_cli.api._flow_session import (
    JsonObject,
    _make_instance,  # pyright: ignore[reportPrivateUsage]
    _raise_for_non_retryable,  # pyright: ignore[reportPrivateUsage]
    _storage_key_from_path,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_workspace import _MIGRATED_FLOW_HOST, WorkspaceSurface  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api.submit_policy import BrowserVisibility, VisibilitySetting

logger = structlog.get_logger(__name__)


def _today() -> date:
    """The local calendar day; tests patch it (#1375)."""
    return date.today()


# Floor for the outbound video status poll. The cheapest extend model takes ~110s,
# so a short interval buys nothing and spends requests against a WAF-scored host.
_MIN_VIDEO_POLL_INTERVAL_S = 5.0

_DataclassT = TypeVar("_DataclassT", bound="DataclassInstance")
_ObservedT = TypeVar("_ObservedT")


def _dc_replace(obj: _DataclassT, /, **changes: Any) -> _DataclassT:
    """Typed wrapper over ``dataclasses.replace`` that preserves the input type.

    The stdlib annotation for ``replace`` is opaque to some analyzers (they infer
    a generic ``DataclassInstance``), which produced spurious argument-type and
    declared-type findings at call sites. Re-declaring it with a ``TypeVar`` makes
    the return type flow through as the concrete request dataclass.
    """
    return _dataclass_replace(obj, **changes)


# #692: how long the post-failure migration re-check keeps watching `page.url`
# for a hop that was still committing when the mint died. Error path only, so a
# successful mint never waits. Small enough that a genuine labs-side reCAPTCHA
# failure is not meaningfully delayed on its way to the user.
_MIGRATION_RECHECK_BUDGET_S = 1.5
_MIGRATION_RECHECK_POLL_S = 0.25


def _refuse_unsent_resolution(transport: object, req: GenerateImageRequest) -> None:
    """Exit 11 before any mint when an experimental transport would drop ``--resolution``.

    Those transports send their own request body, which has no resolution slot, and select
    nothing in Flow's settings pane, so the image would come back at whatever the pane holds
    (#1985). The same check serves the CLI and the MCP queue, which both submit here.
    """
    name = getattr(transport, "name", None)
    if req.resolution is not None and name in EXPERIMENTAL_TRANSPORTS:
        raise ConfigurationError(
            detail=(
                f"--resolution {req.resolution.value} cannot be sent by the experimental "
                f"{name!r} transport: its request carries no resolution and it does not "
                "drive Flow's settings pane"
            ),
            remediation_hint=(
                "Use the default transport (direct_http) or ui_automation, or drop --resolution."
            ),
            charged="no",
            retryable=False,
        )


def _note_submit_attempted(
    on_checkpoint: GenerationCheckpointObserver | None, *, through_retry: bool
) -> None:
    """Write ``submit_attempted``, unless the retry loop will write it itself."""
    if on_checkpoint is not None and not through_retry:
        # The retry loop writes it itself, before each send and before the UI fallback.
        on_checkpoint(GenerationCheckpoint(phase="submit_attempted"))


async def _submit_images(
    surface: GenerationSurface,
    *,
    project_id: str,
    request: GenerateImageRequest,
    on_checkpoint: GenerationCheckpointObserver | None,
    name_resolver: Callable[[str], str | None] | None,
) -> list[GeneratedImage]:
    """Send the image request, naming the refused model when Flow reports its quota (#1999)."""

    try:
        # A class-level lookup: a mock transport answers every instance attribute.
        if hasattr(type(surface.transport), "generate_images_ui"):
            return await surface._images_through_retry(  # pyright: ignore[reportPrivateUsage]
                project_id=project_id,
                request=request,
                on_checkpoint=on_checkpoint,
                name_resolver=name_resolver,
            )
        if on_checkpoint is not None:
            on_checkpoint(GenerationCheckpoint(phase="submit_attempted"))
        # Passed only when set: duck-typed transports that predate #546 keep working.
        resolver_kw: dict[str, Any] = (
            {} if name_resolver is None else {"name_resolver": name_resolver}
        )
        images = await cast("FlowTransportStrategy", surface.transport).generate_images(
            project_id=project_id,
            request=request,
            **resolver_kw,
        )
        return [surface._observed(i, retried=False) for i in images]  # pyright: ignore[reportPrivateUsage]
    except ModelQuotaReachedError as exc:
        exc.with_model(MODEL_LABELS.get(request.model, request.model.value))
        profile = surface.profile_dir.name.removeprefix(PROFILE_DIR_PREFIX)
        exc.resets_at = await asyncio.to_thread(
            quota_reset_estimate,
            profile,
            request.model.value,
            surface.settings.resolved_db_path(),
        )
        raise


def _relay_remote_started(
    on_started: VideoStartedCallback | None,
    on_checkpoint: GenerationCheckpointObserver | None,
) -> VideoStartedCallback | None:
    """``on_started``, preceded by a ``remote_started`` checkpoint when there is an observer."""
    if on_checkpoint is None:
        return on_started
    observer: GenerationCheckpointObserver = on_checkpoint

    def _relay(started: VideoStarted) -> Awaitable[None] | None:
        observer(
            GenerationCheckpoint(
                phase="remote_started",
                operation_id=started.flow_operation_id,
                media_ids=(started.media_id,),
            ),
        )
        return on_started(started) if on_started is not None else None

    return _relay


_LH3_HOST = "lh3.googleusercontent.com"


def _strip_query(url: str) -> str:
    """Return ``url`` with its query string and fragment removed.

    Signed CDN URLs from ``flow-content.google`` carry a time-limited
    ``Signature=...&Expires=...`` query — that's a bearer-style credential
    for the resource. We strip it before passing the URL to ``FlowApiError``
    so it cannot leak via ``str(exc)`` or any log line that formats the
    exception. See docs/SECURITY.md ("No cookies, no tokens, no API keys").
    """
    parts = urlsplit(url)
    # An ``/asb/<token>`` path is itself the capability to fetch the image: keep it out too.
    path = "/asb/<redacted>" if parts.path.startswith("/asb/") else parts.path
    return urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], path, "", ""))


def _validate_fife_url(url: str) -> None:
    """Reject non-HTTPS URLs and hosts outside Google's CDN namespace.

    SSRF guard: ``GeneratedImage.fife_url`` is parsed verbatim from the
    server response. If that response is tampered with (or the DTO is
    constructed from untrusted input), the URL could point to internal
    services (``http://169.254.169.254/``, ``http://localhost:6006/``,
    ``http://127.0.0.1/``, ...). Playwright's ``max_redirects`` does not
    constrain the redirect target host, so this up-front check is paired with
    :func:`_validate_fife_final_url` on the host the response ended on.

    Allowlist: scheme must be ``https`` AND host must be ``flow-content.google``
    or any subdomain of ``.google``. The captured samples (see
    ``samples/captured/06_batchGenerateImages.json``) only ever serve from
    ``flow-content.google``; the ``.google`` allowance is a small concession
    for any future CDN swap that stays inside Google's TLD.
    """
    if "\\" in url:  # "/" to the browser: it would connect to another host than the one read here
        msg = f"Refusing download URL with a backslash, host {download_host(url)!r}"
        raise ValueError(msg)
    parts = urlsplit(url)
    if parts.scheme != "https":
        msg = f"Refusing non-HTTPS download URL: scheme={parts.scheme!r} host={parts.hostname!r}"
        raise ValueError(msg)
    host = parts.hostname or ""
    # flow.google.com: agent-only image tiles serve from an opaque /asb/ URL there (2026-10-04).
    # Since 2026-12-10 some accounts get the image on an iFxMud status reply as
    # ``lh3.googleusercontent.com/asb/<token>`` (#1954): that one host, that one path only.
    lh3_asb = host == _LH3_HOST and parts.path.startswith("/asb/")
    if not (
        host == "flow-content.google"
        or host.endswith(".google")
        or host == _MIGRATED_FLOW_HOST
        or lh3_asb
    ):
        msg = f"Refusing download from unexpected host: {host!r}"
        raise ValueError(msg)


def _validate_fife_final_url(url: str) -> None:
    """Refuse a download whose redirects ended off Google's hosts (SSRF guard, part 2).

    ``flow.google.com/asb/...`` answers with a redirect to ``lh3.google.com``, so the
    final host is checked against the same allowlist the agent-only clip download uses.
    """
    from gflow_cli.api.transports.ui_automation import (  # noqa: PLC0415 - cycle
        _is_allowed_download_host,  # pyright: ignore[reportPrivateUsage]
    )

    if _is_allowed_download_host(url):
        return
    try:
        _validate_fife_url(url)
    except ValueError:
        msg = f"Refusing image download redirected to {download_host(url)!r}"
        raise ValueError(msg) from None


_SAVE_FROM_PROJECT = (
    "The image is in your Flow project; save it from there. Generating again makes a new one."
)


def _guard_image_download(check: Callable[[str], None], url: str, asset: str = "image") -> None:
    """Run a host check on ``url``; its refusal becomes a typed error, because Flow has made
    the image and only the copy failed."""
    try:
        check(url)
    except ValueError as exc:
        # No path: on an unknown host it can carry the token, and users post this error.
        reason = str(exc)
        try:
            parts = urlsplit(url.replace("\\", "/"))  # as the browser reads it
            route = f"{parts.scheme}://{parts.hostname or ''}"
        except ValueError:  # urlsplit's own message can quote credentials
            route, reason = "", "The link is malformed."
        raise WireFormatError(
            detail=f"Flow made the {asset}, but gflow did not download it. {reason}",
            route=route,
            remediation_hint=(
                f"{_SAVE_FROM_PROJECT.replace('image', asset)} Report this error at "
                "https://github.com/ffroliva/gflow-cli/issues so it can be checked and allowed."
            ),
            charged="maybe",
            next_action="reconcile",
        ) from None  # the cause can quote credentials, and the worker logs it


@contextmanager
def _image_already_made(route: str) -> Generator[None]:
    """Any failure to download an image Flow has made says so: a re-run spends quota again
    (#941, #2275). The class, the exit code and the detail of a typed error stay."""
    try:
        yield
    except GFlowError as exc:
        # Not mark_possibly_billed: it keeps `reauth`, and signing in does not recover the image.
        exc.retryable = False
        exc.charged = "maybe"
        exc.next_action = "reconcile"
        exc.remediation = _SAVE_FROM_PROJECT
        raise
    except retryable_engine_errors() as exc:
        raise NetworkError(
            detail=(
                "Flow made the image, but the connection failed on every download attempt "
                f"({type(exc).__name__})"
            ),
            route=route,
            retryable=False,
            remediation_hint=_SAVE_FROM_PROJECT,
        ) from None  # the engine's message quotes the signed link, and the worker logs it


def _keep_headless_fallback(
    setting: VisibilitySetting | str, launched: BrowserVisibility, measured: bool
) -> VisibilitySetting:
    """The setting the retry loop applies to a UI fallback.

    A run launched headless under ``auto`` for a measured headless UI surface (#1554) keeps
    that headless browser when its direct attempt falls back to the UI; anything else keeps
    the setting, so ``auto`` still falls back headed.
    """
    resolved = VisibilitySetting(setting)
    if resolved is VisibilitySetting.AUTO and launched is BrowserVisibility.HEADLESS and measured:
        return VisibilitySetting.HEADLESS
    return resolved


def image_fallback_setting(
    setting: VisibilitySetting | str,
    launched: BrowserVisibility,
    request: GenerateImageRequest,
) -> VisibilitySetting:
    """:func:`_keep_headless_fallback` for the local-reference image surface."""
    from gflow_cli.api.transports.direct_http import _route as direct_route  # noqa: PLC0415

    return _keep_headless_fallback(setting, launched, direct_route.local_file_refs_only(request))


def video_fallback_setting(
    setting: VisibilitySetting | str,
    launched: BrowserVisibility,
    request: GenerateVideoRequest,
    *,
    measured_run: bool = False,
) -> VisibilitySetting:
    """:func:`_keep_headless_fallback` for the measured headless video surfaces: the
    request's own, or a run its caller launched as one (``measured_run``, a plain movie)."""
    from gflow_cli.api.transports.direct_http import _route as direct_route  # noqa: PLC0415

    measured = measured_run or direct_route.headless_video_surface(request) is not None
    return _keep_headless_fallback(setting, launched, measured)


class GenerationSurface(WorkspaceSurface):
    """Generation surface: images and videos, the reCAPTCHA mint, status polling, downloads,
    credits.
    """

    async def get_credits(self) -> CreditsInfo:
        """Return the profile's current Flow credit balance.

        Read from flow.google.com's own ``nzlxg`` reply (#795): the labs session that
        issued the token for ``GET /v1/credits`` answers 410 to every account since
        2026-10-22, and the app on flow.google.com sends no Bearer to aisandbox-pa.
        """
        from gflow_cli.api.transports import migrated_composer  # noqa: PLC0415
        from gflow_cli.api.transports._common import record_observed_host  # noqa: PLC0415

        page = await self._checkout_page()
        try:
            info = await migrated_composer.read_credits(page)
            record_observed_host(self.profile_dir, getattr(page, "url", None))
            return info
        finally:
            self._checkin_page(page)

    async def download(self, name_or_url: str, out_path: Path) -> Path:
        """Download an asset (image or video) to `out_path`. Returns out_path.

        Retries 5xx (transient CDN hiccups) via the tenacity layer. 429 from
        Google's CDN on signed URLs is rare-to-impossible in practice but the
        retry predicate handles it uniformly if it ever happens.

        Raises:
            WireFormatError: when the redirects ended off Google's download hosts
                (SSRF guard, as in :meth:`download_image`).
            NetworkError: when the connection fails on every attempt.
        """
        # Lazy: this leaf's package imports the client.
        from gflow_cli.api.transports._agent_only_download import (  # noqa: PLC0415 - cycle
            is_video_cdn_url,
        )

        url = (
            name_or_url
            if name_or_url.startswith("http")
            else routes.media_download_url(name_or_url)
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        route = "mediaDownload"

        async def attempt() -> Any:
            page = await self._checkout_page()
            try:
                return await page.request.get(url, max_redirects=5, timeout=120_000)
            finally:
                self._checkin_page(page)

        try:
            resp = await self._run_with_retry(attempt, route=route)
        except retryable_engine_errors() as exc:
            raise NetworkError(
                detail=f"The download failed on every attempt ({type(exc).__name__})",
                route=route,
            ) from None  # the engine's message quotes the signed link
        if not is_video_cdn_url(str(resp.url)):
            _guard_image_download(_validate_fife_final_url, str(resp.url), asset="file")
        # Strip query string before logging — signed CDN URLs carry
        # bearer-style tokens (Signature=, Expires=) that must not
        # leak via str(exc) or log lines. See docs/SECURITY.md.
        if resp.status >= 400:
            _raise_for_non_retryable(resp, await resp.text(), route=_strip_query(url))
        out_path.write_bytes(await resp.body())
        return out_path

    async def download_image(
        self,
        image: GeneratedImage,
        out_path: Path,
        *,
        output_root: Path | None = None,
    ) -> AnyPath:
        """Download a generated image's signed ``fifeUrl`` to local disk or cloud storage.

        Distinct from :meth:`download`: ``fifeUrl`` is already a fully
        qualified signed CDN URL on ``flow-content.google`` (carrying
        ``Expires=...&Signature=...``), so we MUST NOT route it through
        ``routes.media_download_url`` — that helper builds the
        labs.google redirect path which doesn't apply here.

        When ``GFLOW_CLI_STORAGE_URI`` is set the file is uploaded to the
        configured cloud backend instead of local disk.
        The actual write target is derived from ``out_path`` relative to the
        configured output directory.

        Returns the final write location (local ``Path`` or cloud ``UPath``).

        Raises:
            FlowApiError: when the CDN responds with a 4xx/5xx status.
            NetworkError: when the connection fails on every attempt.
            WireFormatError: when ``image.fife_url``, or the URL it redirects to,
                is not an HTTPS URL on a trusted Google host (SSRF guard).
        """
        _guard_image_download(_validate_fife_url, image.fife_url)
        # Strip query string before logging — signed CDN URLs carry
        # bearer-style tokens (Signature=, Expires=) that must not
        # leak via str(exc) or log lines. See docs/SECURITY.md.
        route = _strip_query(image.fife_url)

        async def attempt() -> Any:
            page = await self._checkout_page()
            try:
                return await page.request.get(image.fife_url, max_redirects=2, timeout=120_000)
            finally:
                self._checkin_page(page)

        with _image_already_made(route):
            resp = await self._run_with_retry(attempt, route=route)
        _guard_image_download(_validate_fife_final_url, str(resp.url))
        with _image_already_made(route):
            if resp.status >= 400:
                _raise_for_non_retryable(resp, await resp.text(), route=route)
            body = await resp.body()

        # Fail loud if an image request downloaded video content. The agentic
        # gflow_generate_image path has no explicit image-mode toggle — Flow's
        # conversational agent infers image-vs-video from the prompt and can
        # produce a video, whose tile await_images then scrapes as if it were an
        # image. Saving those bytes with an image suffix is a silent corruption
        # that only surfaces far downstream (e.g. Flow 400-rejects the file as an
        # i2v frame -> #125 text-only fallback). Catch it at the download.
        if looks_like_video(body):
            raise WireFormatError(
                detail=(
                    "image download returned video content (ISO-BMFF/WebM magic "
                    "bytes) — the agentic conversational agent likely produced a "
                    "video instead of an image. The agentic arm is only bound "
                    "when asked for by name or by -i instructions, so drop "
                    "--ui-mode agentic / GFLOW_CLI_UI_MODE=agentic / -i "
                    "(auto resolves to classic), or rephrase the prompt."
                ),
                route=route,
            )

        # Resolve the write target: local Path or cloud UPath.
        # Compute a relative key from out_path so cloud keys mirror the local
        # directory structure (images/YYYY-MM-DD/media_id_N.ext).
        storage_uri = self.settings.storage_uri
        if storage_uri:
            key = _storage_key_from_path(out_path, self.settings.output_dir)
            target: AnyPath = storage_path(storage_uri, self.settings.output_dir, key)
        else:
            target = out_path

        # Issue #96: detect actual format from in-memory bytes and correct the
        # suffix before writing — avoids post-write rename (unsupported on cloud).
        target = adjust_key_extension(target, body)
        if output_root is not None and not is_cloud_path(target):
            # Re-verify confinement after suffix correction and network wait (#2066).
            try:
                ensure_output_parent(target, output_root=output_root)
            except ConfigurationError as exc:
                exc.next_action = "reconcile"  # generated already: a rerun bills again
                mark_possibly_billed(exc)
                raise
            except OSError as exc:
                raise ConfigurationError(
                    detail=(
                        f"Could not write the output file ({exc.strerror or type(exc).__name__})"
                    ),
                    remediation_hint=(
                        "Point --out (or GFLOW_CLI_OUTPUT_DIR / GFLOW_CLI_STORAGE_URI) at a "
                        "location this process can write. The asset is still in the Flow project."
                    ),
                    charged="maybe",
                    next_action="reconcile",
                ) from exc
        await write_asset_async(target, body)
        return target

    async def download_video(self, media_id: str, out_path: Path) -> Path:
        """Download a generated video by media ID to disk.

        Wraps :meth:`download` — ``media.getMediaUrlRedirect`` is followed
        transparently; the response body (mp4) is written to ``out_path``.

        Args:
            media_id: The UUID returned in :attr:`VideoStatus.media_id`.
            out_path: Destination file path. Parent directories are created
                if missing.

        Returns:
            ``out_path`` for ergonomic chaining.
        """
        return await self.download(media_id, out_path)

    async def poll_video_status(
        self,
        media_id: str,
        *,
        project_id: str,
        initial_delay_s: float = 90.0,
        poll_interval: float = 10.0,
        timeout_s: float = 900.0,
    ) -> VideoStatus:
        """Poll ``batchCheckAsyncVideoGenerationStatus`` until *media_id* is terminal.

        The **only** outbound video poller in the codebase. Production T2V/I2V
        does not poll: ``ui_automation_video`` passively scans Flow's own captured
        status traffic, which works because the SPA is on-screen polling for its
        own generation. A direct-wire submit (the extend route) gives Flow's UI no
        reason to poll our media id, so that mechanism sees nothing and would sit
        until its deadline. Hence this.

        Shaped after :meth:`_poll_concat_until_done`: every poll is its own
        ``_post_json``, so the Page is checked back in before each sleep. Holding
        a checked-out Page across a sleep self-deadlocks at the default
        ``concurrency=1``.

        ``initial_delay_s`` exists because the cheapest extend model takes ~110s;
        polling immediately spends requests against a WAF-scored host on a job
        that cannot possibly be done. ``poll_interval`` is floored at 5s for the
        same reason — at 2s a 15-segment run would fire ~825 status requests
        instead of ~75.

        Returns the terminal :class:`VideoStatus` on success. Raises
        :class:`ContentPolicyError` when the failure is a safety rejection,
        :class:`FlowApiError` on any other terminal failure, and
        :class:`TransportTimeoutError` on deadline breach. A failed segment has
        still been billed, so it is never returned as a success-shaped object.
        """
        interval = max(poll_interval, _MIN_VIDEO_POLL_INTERVAL_S)
        deadline = time.monotonic() + timeout_s
        if initial_delay_s > 0:
            await asyncio.sleep(initial_delay_s)

        while True:
            resp = await self._post_json(
                routes.CHECK_VIDEO_STATUS,
                {"media": [{"name": media_id, "projectId": project_id}]},
                route_name="batchCheckAsyncVideoGenerationStatus",
            )
            status = parse_video_status(
                cast("JsonObject", resp) if isinstance(resp, dict) else {}, media_id=media_id
            )
            if status.succeeded:
                return status
            if status.is_terminal:
                reasons = ", ".join(status.failure_reasons) or "no reason given"
                detail = f"video generation failed: {reasons}"
                if status.error_message:
                    detail = f"{detail} ({status.error_message})"
                logger.warning(
                    "video.generation_failed",
                    media_id=media_id,
                    failure_reasons=list(status.failure_reasons),
                )
                if any(r in CONTENT_SAFETY_REASONS for r in status.failure_reasons):
                    raise ContentPolicyError(detail, route="batchCheckAsyncVideoGenerationStatus")
                raise FlowApiError(detail, route="batchCheckAsyncVideoGenerationStatus")
            if time.monotonic() >= deadline:
                raise TransportTimeoutError(
                    f"video {media_id} did not finish within {timeout_s:.0f}s "
                    f"(last status: {status.status})",
                    # #1201: submitted, so it may still finish and bill; find it first.
                    next_action="reconcile",
                    operation_id=media_id,
                )
            await asyncio.sleep(interval)

    async def _mint_recaptcha_token(self, action: str) -> str:
        """Mint a single-use reCAPTCHA Enterprise token via the client's Page.

        Flow's `batchGenerateImages` (and `batchAsyncGenerateVideoText`) endpoints
        reject requests with empty / stale tokens with HTTP 403 "reCAPTCHA
        evaluation failed". Tokens are single-use, ~2 min TTL — mint fresh per call.

        Extracted from `_drive_image_generation` so unit tests can monkeypatch
        the mint without standing up a real Playwright Page + reCAPTCHA
        Enterprise script (which requires loading `enterprise.js` from Google).
        Production code path is unchanged.
        """
        page = await self._checkout_page()
        try:
            # #673: this runs BEFORE the UI transport, so none of its migration
            # guards can fire first. On a moved account the pool page is the
            # flow.google.com ROOT GRID, which carries no recaptcha/enterprise.js —
            # bail to exit 36 here instead of a bare RecaptchaError.
            #
            # Be precise about WHY, because the imprecise version misdirects whoever
            # ports this next: flow.google.com is NOT unable to mint. Measured
            # 2026-09-06 (scripts/dev/spike_migrated_recaptcha_mint.py) on the same
            # page pool — `/project/<id>` there carries the enterprise script and
            # site key 6LdsFiUsAAAA…, and a mint returns a 2404-char token. Only the
            # root grid, which is where the client-side handoff leaves the pooled
            # bootstrap page, has no script at all.
            #
            # Image generation no longer reaches this method on the UI transport
            # (#891: it never read the token). The guard stays for the callers that
            # genuinely send one -- the experimental HTTP image transports, upscale
            # and extend -- where a labs page can hand off mid-mint.
            raise_if_migrated(page, at="mint_recaptcha_token")
            # Patchright evaluates in an isolated world by default, where the
            # page's main-world ``grecaptcha`` global is undefined; the resolver
            # supplies ``isolated_context=False`` for patchright ({} for playwright).
            minter = TokenMinter(page, mint_evaluate_kwargs=mint_evaluate_kwargs())
            try:
                return await minter.mint(action)
            # Deliberately broad. Both of `TokenMinter`'s evaluates now raise
            # `RecaptchaError` (#915; the site-key read was unguarded until then and
            # surfaced a RAW Playwright error), but the minter is not the only code in
            # this block, and the re-classification below must see any failure a hop
            # mid-mint can cause. Nothing is swallowed: the original propagates
            # untouched unless the page turns out to be migrated.
            except Exception:
                # #692: the guard above is a point-in-time read, and the handoff
                # to flow.google.com is a CLIENT-SIDE navigation that can land
                # while we are minting. The bootstrap's own `await_url_settled`
                # does not close the window either — it is skipped entirely for a
                # profile latched at NOT_REDIRECTED (`settle = cached !=
                # NOT_REDIRECTED`), which is the population #643 was written for.
                # So a moved account can read as labs at the guard, hop, and then
                # fail here for want of `recaptcha/enterprise.js`.
                #
                # Re-classify on the FAILURE path only: free when the mint
                # succeeds, and correct whenever the hop lands, rather than
                # depending on it landing before a particular line. A genuine
                # labs-side reCAPTCHA failure still propagates as RecaptchaError.
                # One instantaneous read still loses the race. Playwright updates
                # `page.url` on `framenavigated`, so a mint that dies WHILE the
                # navigation is committing reads the old host on an account that
                # is in fact migrated. Poll for a bounded moment instead: this is
                # already the error path, so the wait costs a successful run
                # nothing, and it turns "who won this instant" into "did the hop
                # land at all".
                try:
                    deadline = time.monotonic() + _MIGRATION_RECHECK_BUDGET_S
                    while True:
                        raise_if_migrated(page, at="mint_recaptcha_token_after_failure")
                        probed_url = getattr(page, "url", None)
                        if time.monotonic() >= deadline:
                            break
                        await asyncio.sleep(_MIGRATION_RECHECK_POLL_S)
                except FlowHostMigratedError:
                    raise
                except Exception:
                    # The re-check is a PROBE, and `page.url` can itself raise on a
                    # dead page. `_common.flow_host_kind` is total by construction
                    # for exactly this reason — "a probe error must never displace
                    # the real failure" — but reaching it requires the URL read.
                    # Swallowed so the caller still sees what actually went wrong;
                    # widening the outer handler is what made this reachable.
                    logger.debug("recaptcha_mint_migration_probe_failed", exc_info=True)
                else:
                    # Still reads as labs. That is the discriminating observation
                    # for #692 — the reporter's failure could NOT be reproduced
                    # here (the hop wins the race on this machine and the guard
                    # classifies correctly), so record where the page actually was
                    # rather than spending a round trip asking. The URL is the same
                    # value ``raise_if_migrated`` already logs on the bail path.
                    logger.warning(
                        "recaptcha_mint_failed_off_migrated_host",
                        url=probed_url,
                    )
                raise
        finally:
            self._checkin_page(page)

    async def _drive_images_generation(
        self,
        *,
        project_id: str,
        req: GenerateImageRequest,
        recaptcha_action: str,
        on_checkpoint: GenerationCheckpointObserver | None = None,
        name_resolver: Callable[[str], str | None] | None = None,
    ) -> list[GeneratedImage]:
        """Call the transport once and return all images, minting first only for a
        transport that sends the token itself.

        ``req.count`` controls how many images Flow generates (1–4). The UI
        transport clicks the matching x{N} tab so one submission produces N
        images; other transports may fan-out internally, but that is their
        concern. The UI transport never reads ``recaptcha_token`` (#891), so it
        gets no client mint; the HTTP image transports do.

        ``on_checkpoint`` (Task C1) receives a ``submit_attempted`` observation
        immediately before the credit-spending transport call, then a
        ``remote_started`` observation carrying the generated media/workflow
        UUIDs — the first point the image handle is observable.
        """
        if self.transport is None:
            msg = "FlowApiClient.transport is None — call generate_image inside 'async with client'"
            raise RuntimeError(
                msg,
            )
        # Flow's date, so it is read on Flow's path: another provider never comes through here.
        warn_if_retiring(
            req.model, today=_today(), resolution=resolve_local_catalog(self.profile_dir)
        )
        _refuse_unsent_resolution(self.transport, req)
        page_owned_fn = getattr(self.transport, "uses_page_owned_image_recaptcha", None)
        page_owned = callable(page_owned_fn) and bool(page_owned_fn())
        if page_owned:
            # #891: a transport that drives Flow's own page never reads
            # `recaptcha_token` -- the page mints its own on click -- so a client
            # mint here is dead weight at best. At worst it runs on whatever page the
            # pool hands out, which after a successful migrated run is about:blank,
            # and turns the transport's precise exit 36 into a misleading
            # RecaptchaError. Unported forms are refused by the transport's router.
            req_with_token = req
        else:
            token = await self._mint_recaptcha_token(recaptcha_action)
            req_with_token = _dc_replace(req, recaptcha_token=token)
        # Sent once on every transport. #1010: a page-owned call IS the billed click, and
        # an error after it does not mean nothing was made (one retry left 2 images).
        # #1275: an HTTP transport sends a single-use token, so a resend is refused or
        # spends the image quota twice. The one exception is a direct submit Flow refused
        # as not billed: the retry loop sends it once more from a fresh browser.
        try:
            images = await _submit_images(
                self,
                project_id=project_id,
                request=req_with_token,
                on_checkpoint=on_checkpoint,
                name_resolver=name_resolver,
            )
        except (NetworkError, TransportTimeoutError, *retryable_engine_errors()) as exc:
            if page_owned:
                raise
            # First line only: keeps the cause (`net::ERR_...`, the HTTP status) without
            # Playwright's call log.
            cause = (str(exc).strip().splitlines() or [""])[0][:160]
            raise NetworkError(
                detail=f"{type(exc).__name__} on an image submit ({cause}); not resent",
                instance=_make_instance(),
                route=routes.batch_generate_images_url(project_id),
                next_action="reconcile",
                remediation_hint=(
                    "Flow may have accepted this image request before the error, so gflow "
                    "did not resend it. Check the project in Flow for the new image before "
                    "running the command again."
                ),
            ) from exc
        if not images:
            raise ContentPolicyError(
                detail="empty media[]",
                instance=_make_instance(),
                route=routes.batch_generate_images_url(project_id),
            )
        if len(images) < req.count:
            # #1489: these exist and may be billed, so the run keeps them instead of failing.
            logger.warning(
                "client.images_missing",
                requested=req.count,
                returned=len(images),
                hint=IMAGES_MISSING_HINT,
            )
        # getattr: a caller-owned transport may return image objects without the field.
        direct = any(getattr(img, "transport", None) == "direct_http" for img in images)
        telemetry.note_transport("direct" if direct else "ui")
        if on_checkpoint is not None:
            on_checkpoint(
                GenerationCheckpoint(
                    phase="remote_started",
                    media_ids=tuple(img.media_name for img in images),
                    workflow_ids=tuple(img.workflow_id for img in images),
                ),
            )
        return images

    async def _images_through_retry(
        self,
        *,
        project_id: str,
        request: GenerateImageRequest,
        on_checkpoint: GenerationCheckpointObserver | None,
        name_resolver: Callable[[str], str | None] | None,
    ) -> list[GeneratedImage]:
        """A direct-capable transport, through the refusal retry loop (Task 13)."""

        from gflow_cli.api.transports.direct_http import _route as direct_route  # noqa: PLC0415

        def transport() -> DirectImages:
            return cast("DirectImages", self.transport)  # re-read: a relaunch replaces it

        return await run_with_retry(
            cast("RetryHost", self),
            direct=lambda before: transport().generate_images(
                project_id=project_id,
                request=request,
                name_resolver=name_resolver,
                on_before_submit=before,
            ),
            ui=lambda: transport().generate_images_ui(
                project_id=project_id, request=request, name_resolver=name_resolver
            ),
            setting=image_fallback_setting(
                self.settings.browser_visibility, cast("RetryHost", self).visibility, request
            ),
            on_checkpoint=on_checkpoint,
            observe=lambda images, retried: [self._observed(i, retried) for i in images],
            no_ui_fallback=(
                direct_route.direct_only_refusal if direct_route.direct_only(request) else None
            ),
        )

    async def _drive_image_generation(
        self,
        *,
        project_id: str,
        req: GenerateImageRequest,
        recaptcha_action: str,
        on_checkpoint: GenerationCheckpointObserver | None = None,
        name_resolver: Callable[[str], str | None] | None = None,
    ) -> GeneratedImage:
        """Single-image shortcut — delegates to ``_drive_images_generation`` with count=1.

        Forces ``count=1`` on the request before delegating so that callers
        constructing a :class:`GenerateImageRequest` with ``count>1`` and then
        invoking the single-image API still receive exactly one image (no
        silent discard).

        When the transport returns more images than the requested ``count=1``
        (typically because the generation-settings panel was not found and Flow
        used its own default count, billing the account for the extra
        generations), a ``client.generate_image_extra_returned`` warning is
        logged so the caller can investigate.
        """
        req_one: GenerateImageRequest = _dc_replace(req, count=1)
        images = await self._drive_images_generation(
            project_id=project_id,
            req=req_one,
            recaptcha_action=recaptcha_action,
            on_checkpoint=on_checkpoint,
            name_resolver=name_resolver,
        )
        if len(images) > 1:
            logger.warning(
                "client.generate_image_extra_returned",
                requested=1,
                returned=len(images),
                extra_media_ids=[img.media_name for img in images[1:]],
                hint=(
                    "Flow generated more images than requested — the "
                    "generation-settings panel selector may have missed and Flow "
                    "used its own default count. The extra image(s) were billed "
                    "to your account but not saved. Use `gflow image t2i -n 2` to "
                    "request and save multiple images explicitly."
                ),
            )
        return images[0]

    async def generate_image(
        self,
        *,
        project_id: str | None = None,
        req: GenerateImageRequest,
        recaptcha_action: str = "imageGeneration",
        on_checkpoint: GenerationCheckpointObserver | None = None,
        name_resolver: Callable[[str], str | None] | None = None,
    ) -> GeneratedImage:
        """Single-shot Imagen/Narwhal image generation.

        Spec C2: the mint lives in :meth:`_drive_image_generation`. The submit is sent
        once on every transport (#1010, #1275): its reCAPTCHA token is single-use.
        Multi-image fan-out is the caller's responsibility
        (see ``generate_images_batch``); this method always returns the FIRST
        media item.

        When ``project_id`` is ``None``, a new Flow project is created
        automatically via :meth:`create_project`.  Existing callers that supply
        an explicit ``project_id`` are unaffected.

        """
        try:
            resolved_project_id: str
            if project_id is None:
                project = await self.create_project()
                resolved_project_id = project.project_id
            else:
                resolved_project_id = project_id
            return await self._drive_image_generation(
                project_id=resolved_project_id,
                req=req,
                recaptcha_action=recaptcha_action,
                on_checkpoint=on_checkpoint,
                name_resolver=name_resolver,
            )
        except Exception as e:
            await self._raise_with_incident(e, phase="image_generation")

    async def generate_images_batch(
        self,
        *,
        project_id: str | None = None,
        req: GenerateImageRequest,
        count: int = 1,
        recaptcha_action: str = "imageGeneration",
        on_checkpoint: GenerationCheckpointObserver | None = None,
        name_resolver: Callable[[str], str | None] | None = None,
    ) -> list[GeneratedImage]:
        """Generate ``count`` images using Flow's native count selector (1–4).

        One transport call, one submission round-trip — the UI transport clicks
        the x{count} tab so Flow produces N images in one shot.

        Args:
            project_id: Flow project ID.  When ``None``, a new project is
                created automatically via :meth:`create_project`.
            req: Shared request (prompt, aspect, reference image, ...).
            count: How many images to generate (1–4, Flow's UI cap).

        Raises:
            ValueError: if ``count`` is outside ``[1, 4]``.
        """
        if not 1 <= count <= 4:
            msg = f"count must be between 1 and 4, got {count}"
            raise ValueError(msg)

        try:
            resolved_project_id: str
            if project_id is None:
                project = await self.create_project()
                resolved_project_id = project.project_id
            else:
                resolved_project_id = project_id

            req_with_count: GenerateImageRequest = _dc_replace(req, count=count)
            return await self._drive_images_generation(
                project_id=resolved_project_id,
                req=req_with_count,
                recaptcha_action=recaptcha_action,
                on_checkpoint=on_checkpoint,
                name_resolver=name_resolver,
            )
        except Exception as e:
            await self._raise_with_incident(e, phase="image_batch")

    async def generate_video(
        self,
        *,
        req: GenerateVideoRequest,
        project_id: str | None = None,
        out_dir: Path | None = None,
        poll_timeout_s: float = 600.0,
        download: bool = True,
        on_started: VideoStartedCallback | None = None,
        on_checkpoint: GenerationCheckpointObserver | None = None,
        name_resolver: Callable[[str], str | None] | None = None,
    ) -> VideoResult:
        """Generate a video via the transport's ``generate_video`` method.

        Routes all video generation through a single client boundary so the
        data-layer recorder (Task 8) can hook in at one place.

        ``on_checkpoint`` (Task C1) receives a ``submit_attempted`` observation
        immediately before the credit-spending transport call, then a
        ``remote_started`` observation (via the transport's ``on_started`` hook
        — the first point the video handle is observable). ``operation_id`` is
        best-effort/optional: it is captured when the generate response
        includes ``operations[0].operation.name``, and is ``None`` when that
        field is absent (observed on veo-lite too, not only omni-flash, live
        2026-07-21). ``media_id`` is the canonical handle used for polling and
        download.

        Raises:
            RuntimeError: transport is None (client not entered) or the transport
                doesn't implement :class:`VideoCapableTransport`.
            BrowserSessionClosedError: Playwright target was closed mid-call.
        """
        if self.transport is None:
            msg = "FlowApiClient.transport is None - call generate_video inside 'async with client'"
            raise RuntimeError(
                msg,
            )
        if not isinstance(self.transport, VideoCapableTransport):
            msg = f"transport {type(self.transport).__name__} does not support video generation"
            raise RuntimeError(
                msg,
            )

        if req.model is not None:
            # #1375: every video route passes here, so this is the one place a model Flow is
            # retiring gets its warning. It never refuses: Flow's menu decides (exit 11).
            warn_if_retiring(
                req.model, today=_today(), resolution=resolve_local_catalog(self.profile_dir)
            )

        if project_id is None:
            # #864: as generate_image does. Leaving it to the transport meant the labs
            # gallery's "new project" click, which cannot reach flow.google.com's
            # projects page; create_project reaches both hosts.
            try:
                project_id = (await self.create_project()).project_id
            except Exception as e:
                await self._raise_with_incident(e, phase="video_generation")

        # A class-level lookup, as for images: a mock transport answers every attribute.
        through_retry = hasattr(type(self.transport), "generate_video_ui")
        _note_submit_attempted(on_checkpoint, through_retry=through_retry)
        wrapped_on_started = _relay_remote_started(on_started, on_checkpoint)

        try:
            # Kwarg passed only when set — same #546 compat rule as
            # _drive_images_generation.
            resolver_kw: dict[str, Any] = (
                {} if name_resolver is None else {"name_resolver": name_resolver}
            )
            if through_retry:
                return await self._video_through_retry(
                    request=req,
                    project_id=project_id,
                    out_dir=out_dir,
                    poll_timeout_s=poll_timeout_s,
                    download=download,
                    on_started=wrapped_on_started,
                    on_checkpoint=on_checkpoint,
                    resolver_kw=resolver_kw,
                )
            video = await self.transport.generate_video(
                request=req,
                project_id=project_id,
                out_dir=out_dir,
                poll_timeout_s=poll_timeout_s,
                download=download,
                on_started=wrapped_on_started,
                **resolver_kw,
            )
            return self._observed(video, retried=False)

        except Exception as e:
            await self._raise_with_incident(e, phase="video_generation")

    def _observed(self, result: _ObservedT, retried: bool) -> _ObservedT:
        """Stamp the path a result took (visibility, retried) and log it.

        A transport without a direct path never enters the retry loop, so its results are
        stamped with the launch visibility and ``retried=False``. Objects a caller-owned
        transport returns that are not image or video results pass unchanged.
        """
        if not isinstance(result, (GeneratedImage, VideoResult)):
            return result
        stamped = _dc_replace(result, visibility=self.visibility.value, retried=retried)
        logger.info(
            "generation.path",
            route=stamped.route,
            visibility=stamped.visibility,
            retried=stamped.retried,
        )
        return cast("_ObservedT", stamped)

    async def _video_through_retry(
        self,
        *,
        request: GenerateVideoRequest,
        project_id: str,
        out_dir: Path | None,
        poll_timeout_s: float,
        download: bool,
        on_started: VideoStartedCallback | None,
        on_checkpoint: GenerationCheckpointObserver | None,
        resolver_kw: dict[str, Any],
    ) -> VideoResult:
        """A direct-capable transport, through the refusal retry loop (Task 14).

        ``frame_uploads`` lives for this one call, so a retry after a refusal reuses the
        start frame the first attempt uploaded instead of storing it twice.
        """
        frame_uploads: dict[Path, str] = {}

        def transport() -> DirectHttpTransport:
            return cast("DirectHttpTransport", self.transport)  # re-read: a relaunch replaces it

        return await run_with_retry(
            cast("RetryHost", self),
            direct=lambda before: transport().generate_video(
                request=request,
                project_id=project_id,
                out_dir=out_dir,
                poll_timeout_s=poll_timeout_s,
                download=download,
                on_started=on_started,
                on_before_submit=before,
                frame_uploads=frame_uploads,
            ),
            ui=lambda: transport().generate_video_ui(
                request=request,
                project_id=project_id,
                out_dir=out_dir,
                poll_timeout_s=poll_timeout_s,
                download=download,
                on_started=on_started,
                **resolver_kw,
            ),
            setting=video_fallback_setting(
                self.settings.browser_visibility,
                cast("RetryHost", self).visibility,
                request,
                measured_run=self.measured_ui_surface,
            ),
            on_checkpoint=on_checkpoint,
            observe=self._observed,
        )

    async def edit_video(  # noqa: PLR0913
        self,
        *,
        req: EditVideoRequest,
        project_id: str,
        out_dir: Path | None = None,
        poll_timeout_s: float = 600.0,
        download: bool = True,
        on_started: VideoStartedCallback | None = None,
        on_checkpoint: GenerationCheckpointObserver | None = None,
    ) -> VideoResult:
        """One video-to-video edit through Flow's own UI on flow.google.com. Costs credits.

        The caller owns the project, so it is created only after the inputs are valid
        (:func:`~gflow_cli.api.transports.migrated_video_edit.validate_edit_inputs`).
        """
        from gflow_cli.api.transports.migrated_video_edit import (  # noqa: PLC0415
            validate_edit_inputs,
        )

        if self.transport is None:
            msg = "FlowApiClient.transport is None - call edit_video inside 'async with client'"
            raise RuntimeError(msg)
        if not isinstance(self.transport, VideoEditCapableTransport):
            msg = f"transport {type(self.transport).__name__} does not support video editing"
            raise RuntimeError(msg)
        await validate_edit_inputs(req)
        warn_if_retiring(
            req.model, today=_today(), resolution=resolve_local_catalog(self.profile_dir)
        )
        try:
            return await self.transport.edit_video(
                request=req,
                project_id=project_id,
                out_dir=out_dir,
                poll_timeout_s=poll_timeout_s,
                download=download,
                on_started=on_started,
                on_checkpoint=on_checkpoint,
            )
        except Exception as e:
            await self._raise_with_incident(e, phase="video_edit")
