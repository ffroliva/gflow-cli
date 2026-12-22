"""Media edit surface: upscale and extend an existing image or clip.

Split out of ``client.py`` (#1249); ``FlowApiClient`` composes it. Method
bodies are unchanged.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import structlog

from gflow_cli.api import routes, video_extend
from gflow_cli.api._flow_retry import run_with_retry
from gflow_cli.api.credit_cap import enforce_credit_cap
from gflow_cli.api.generation_route import (
    Route,
    plan_visibility,
)
from gflow_cli.api.image import ASPECT_TO_CLI, Aspect
from gflow_cli.api.image_layers import (
    SVG_MEASURED_ASPECTS,
    DecomposeLayersResult,
    LayeredSvgResult,
    infer_aspect_for_image,
    validate_svg_image_count,
)
from gflow_cli.api.image_upscale import (
    TargetResolution,
    UpsampleImageRequest,
    build_upsample_image_body,
)
from gflow_cli.api.submit_policy import VisibilitySetting, mark_possibly_billed
from gflow_cli.api.transports._common import raise_if_migrated
from gflow_cli.api.transports.migrated_video_upscale import DEFAULT_VIDEO_SCALE
from gflow_cli.api.video import (
    media_name_from_generate_response,
)
from gflow_cli.api.video_extend import ExtendStarted
from gflow_cli.errors import (
    ConfigurationError,
    DataStoreError,
    FlowHostMigratedError,
    GFlowError,
    UiModeUnavailableError,
    UpscaleUnavailableError,
    WafRejectionError,
    WireFormatError,
)
from gflow_cli.paths import adjust_key_extension, ensure_output_parent
from gflow_cli.storage import AnyPath, write_asset_async

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator

    from playwright.async_api import Page

    from gflow_cli.api._flow_retry import BeforeSubmit, RetryHost
    from gflow_cli.api.dto import GenerationCheckpointObserver
    from gflow_cli.api.transports.direct_http import DirectHttpTransport
    from gflow_cli.api.transports.direct_http._upscale import UpscaleSource
    from gflow_cli.api.transports.migrated_extend import ExtendOutcome, ExtendStartedCallback
    from gflow_cli.config import Settings
from gflow_cli.api._flow_generation import GenerationSurface, _dc_replace  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api._flow_session import JsonObject, RelaunchFailed, _make_instance  # pyright: ignore[reportPrivateUsage]

logger = structlog.get_logger(__name__)


def upscale_catalog_row(
    settings: Settings, profile_dir: Path, media_id: str
) -> dict[str, Any] | None:
    """The local catalog row a direct upscale routes on, or ``None`` (no catalog, no row, or
    an unreadable catalog), with a row Flow's listing resolved for it in this call laid over:
    the listing names the clip's current workflow, the catalog may predate an extension
    (#1900). Read before any browser work, by the client and by the caller that plans the
    launch visibility."""
    listed = _listed_rows.get((profile_dir, media_id))
    row = _catalog_row(settings, profile_dir, media_id)
    return row if listed is None else {**(row or {}), **listed}


#: Rows :func:`remember_listed_row` resolved from Flow's project listing, per process.
# Kept for one upscale call only (see listed_row_scope): a clip extended later, under a
# long-lived serve or MCP process, is read from the listing again.
_listed_rows: dict[tuple[Path, str], dict[str, str]] = {}


def remember_listed_row(profile_dir: Path, media_id: str, row: dict[str, str]) -> None:
    """Lay ``row`` over ``media_id``'s catalog row for the current upscale call
    (:func:`listed_row_scope` forgets it). ``row`` is what Flow's listing names when it does
    not confirm the catalog row's workflow and aspect (a workflow id and aspect, or a workflow
    id marked ``source: unroutable``), or ``{"source": "unconfirmed"}`` alone when a 4K upscale
    could not have the listing confirm the row (#1900)."""
    _listed_rows[(profile_dir, media_id)] = row


@contextmanager
def listed_row_scope(profile_dir: Path, media_id: str) -> Generator[None, None, None]:
    """One upscale call (its no-browser reads and the browser path): the row the listing
    resolved for ``media_id`` is forgotten when it ends."""
    try:
        yield
    finally:
        _listed_rows.pop((profile_dir, media_id), None)


def _catalog_row(settings: Settings, profile_dir: Path, media_id: str) -> dict[str, Any] | None:
    from gflow_cli.data.queries import get_video_source

    db_path = settings.resolved_db_path()
    if not db_path.exists():
        return None
    # paths.profile_subdir names a profile's directory ``profile_<name>``.
    profile_name = profile_dir.name.removeprefix("profile_")
    try:
        return get_video_source(db_path=db_path, profile_name=profile_name, media_id=media_id)
    except (DataStoreError, OSError) as exc:
        logger.info("video.upscale_catalog_unread", cause=type(exc).__name__)
        return None


def upscale_out_path(out_path: Path, media_id: str, requested: str | None, exported: str) -> Path:
    """Where an upscale is saved: ``<media_id>_<scale>`` for the default rule, else
    ``out_path`` with the exported format's extension."""
    ext = ".gif" if exported == "270p" else ".mp4"
    if requested is None:
        return out_path.with_name(f"{media_id}_{exported}{ext}")
    return out_path if out_path.suffix.lower() == ext else out_path.with_suffix(ext)


# upsampleImage returns the upscaled image inline as base64 in `encodedImage`
# (~3.8–5.1 MB observed for 2K). Cap before b64decode to avoid OOM on a
# pathological 4K PNG; 50 MB base64 ≈ 37 MB decoded gives generous headroom.
MAX_UPSAMPLE_B64_LEN = 50 * 1024 * 1024


def _decode_upsample_response(resp: object) -> bytes:
    """The PNG/JPEG bytes in an ``upsampleImage`` reply; the base64 is never logged."""
    resp_obj: JsonObject = cast("JsonObject", resp) if isinstance(resp, dict) else {}
    encoded = str(resp_obj.get("encodedImage") or "")
    if not encoded:
        raise WireFormatError(
            detail="upsampleImage response missing encodedImage",
            instance=_make_instance(),
            route="upsampleImage",
            discovery={"keys": sorted(resp_obj)},
        )
    if len(encoded) > MAX_UPSAMPLE_B64_LEN:
        # Reject before decode — never log the body (mitigation: no MBs in logs).
        raise WireFormatError(
            detail=(
                f"upscaled image exceeds the {MAX_UPSAMPLE_B64_LEN // (1024 * 1024)} MB size cap"
            ),
            route="upsampleImage",
        )
    try:
        image_bytes = base64.b64decode(encoded)
    except ValueError as exc:  # binascii.Error subclasses ValueError
        raise WireFormatError(
            detail="upsampleImage returned undecodable image data",
            route="upsampleImage",
        ) from exc
    del encoded  # drop the multi-MB payload promptly
    if not _is_png_or_jpeg(image_bytes):
        raise WireFormatError(
            detail="upscaled output is not a valid PNG/JPEG",
            route="upsampleImage",
        )
    return image_bytes


def _is_png_or_jpeg(data: bytes) -> bool:
    """True if *data* begins with a PNG or JPEG magic-byte signature.

    Guards against writing a non-image payload (e.g. an error blob that decoded
    as base64) to an image file. PNG: ``89 50 4E 47 0D 0A 1A 0A``; JPEG/JFIF:
    ``FF D8 FF``.
    """
    return data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff"


#: Video download-menu scales measured headless (``_cli_helpers.HEADLESS_UI_SURFACES``).
_HEADLESS_MENU_SCALES = frozenset({"720p", "270p", "4k"})
#: The menu's default order after two refused direct 1080p attempts: 1080p is not sent again.
_AFTER_REFUSAL_SCALES = ("720p", "270p")


def _image_refusal_hint(setting: VisibilitySetting) -> str:
    """Both direct image upscale attempts refused: image upscale has no visibility flag, and
    under ``auto`` the second attempt already ran headed."""
    hint = (
        "Both attempts were refused and nothing was charged. Wait for the 30-60 minute "
        "cooldown described in docs/ACCOUNT_SAFETY.md before trying again"
    )
    if setting is VisibilitySetting.HEADLESS:
        return f"{hint}, or set GFLOW_CLI_BROWSER_VISIBILITY=headed."
    return f"{hint}; the second attempt already ran in a headed browser."


def _video_refusal_hint(setting: VisibilitySetting, exported: str) -> str:
    """Both direct video upscale attempts refused (#1573).

    On one account whose download menu did not offer the scale, every ``p0UkFb`` (about 40,
    three clips) was refused this way, and no new page, process, headed browser or hour of
    waiting cleared it; so the hint points to the download options first. ``next_action``
    stays ``wait``: on an account that is offered the scale, the cooldown, or a headed retry
    when the retry ran headless, is still what can help.
    """
    hint = (
        "Both attempts were refused and nothing was charged. On one account whose download "
        "menu did not offer the scale, Flow refused every upscale request this way. Check that "
        f"the clip's download options in Google Flow offer {exported}; if they do, wait for the "
        "30-60 minute cooldown described in docs/ACCOUNT_SAFETY.md before trying again"
    )
    if setting is VisibilitySetting.HEADED:
        return f"{hint}; the second attempt already ran in a headed browser."
    return f"{hint}, or retry with --browser-visibility headed (MCP browser_visibility='headed')."


class MediaEditSurface(GenerationSurface):
    """Media edit surface: upscale and extend an existing image or clip."""

    #: The route the last successful ``upsample_video`` or ``upsample_image`` took (direct,
    #: or the download menu), which can differ from the planned one when a direct attempt
    #: falls back. Set by every path of those calls; declared without a default so the facade
    #: contract is unchanged.
    upscale_route: Route
    #: The scale the last successful ``upsample_video`` exported: the one asked for, or with
    #: none asked for, the one the default resolved to (#1344).
    upscale_scale: str

    async def capability_listing(self, project_id: str) -> JsonObject:
        """`projectInitialData` for *project_id*, fetched once per client session.

        The model catalogue and the account's tier cannot change mid-run, so a
        chained extend must not re-fetch per segment: at N=15 that is 15 extra
        requests to a WAF-scored host for a constant.
        """
        cached = self._extend_listing_cache.get(project_id)
        if cached is None:
            cached = await self.fetch_project_listing(project_id)
            self._extend_listing_cache[project_id] = cached
        return cached

    async def extend_video(
        self,
        *,
        media_id: str,
        project_id: str,
        scene_id: str,
        position: int,
        prompt: str,
        aspect: str = "16:9",
        seed: int | None = None,
        recaptcha_action: str = "VIDEO_GENERATION",
        max_credits: int | None = None,
    ) -> ExtendStarted:
        """Continue an existing clip by another 8 seconds. Costs credits.

        Direct-wire ``POST /v1/video:batchAsyncGenerateVideoExtendVideo``, verified
        live 2026-08-31. Unlike T2V/I2V — which ride ``ui_automation_video`` and
        passively capture Flow's own request — this composes the body itself, so
        it also owns its polling (see :meth:`poll_video_status`).

        Returns as soon as Flow schedules the job. Poll the returned ``media_id``
        for the result.
        """
        listing = await self.capability_listing(project_id)
        service_tier = video_extend.account_service_tier(listing)
        model_key, unit_cost = video_extend.resolve_extend_model(
            listing, service_tier=service_tier, aspect=aspect
        )
        enforce_credit_cap(quoted=unit_cost, max_credits=max_credits, route="labs video extend")
        # When Flow moves the extend family again — it has moved once already —
        # this single line is the diagnosis. The raw creditMapping table is NOT
        # logged; only the decision and the inputs that produced it.
        logger.info(
            "extend_model_resolved",
            model_key=model_key,
            service_tier=service_tier,
            unit_cost=unit_cost,
            candidate_count=len(video_extend.extract_video_models(listing)),
        )
        try:
            req = video_extend.ExtendVideoRequest(
                media_id=media_id,
                project_id=project_id,
                scene_id=scene_id,
                position=position,
                prompt=prompt,
                model_key=model_key,
                aspect=aspect,
                seed=seed,
            )
        except ValueError as exc:
            error = ConfigurationError(
                str(exc),
                remediation_hint=(
                    "Correct the extend request inputs, including non-empty prompt text."
                ),
            )
            raise error from exc
        token = await self._mint_recaptcha_token(recaptcha_action)
        body = req.to_wire(
            session_id=f";{int(time.time() * 1000)}",
            token=token,
            batch_id=str(uuid.uuid4()),
        )
        resp = await self._post_json(
            routes.EXTEND_VIDEO,
            body,
            route_name="batchAsyncGenerateVideoExtendVideo",
            billed=True,
        )
        data = cast("JsonObject", resp) if isinstance(resp, dict) else {}
        workflows = data.get("workflows")
        workflow_id = ""
        if isinstance(workflows, list) and workflows and isinstance(workflows[0], dict):
            workflow_id = str(cast("JsonObject", workflows[0]).get("name") or "")
        try:
            media_id = media_name_from_generate_response(data)
        except ValueError as exc:
            error = WireFormatError(
                str(exc),
                remediation_hint=(
                    "The extend response was malformed. Check the scene on Flow for any accepted "
                    "segment before continuing."
                ),
            )
            raise error from exc
        return ExtendStarted(
            media_id=media_id,
            workflow_id=workflow_id,
            model_key=model_key,
            unit_cost=unit_cost,
        )

    async def upsample_image(
        self,
        *,
        media_id: str,
        project_id: str,
        target_resolution: TargetResolution,
        out_path: Path,
        recaptcha_action: str = "IMAGE_GENERATION",
    ) -> AnyPath:
        """Incident/typed-error boundary for the upscale path (WireFormat/WAF
        failures here are exactly the discovery evidence the recorder exists
        to keep — e.g. the open unexplained HTTP 400 class)."""
        self.upscale_route = Route.UI  # until the direct route is taken
        try:
            return await self._upsample_image_impl(
                media_id=media_id,
                project_id=project_id,
                target_resolution=target_resolution,
                out_path=out_path,
                recaptcha_action=recaptcha_action,
            )
        except Exception as e:
            await self._raise_with_incident(e, phase="image_upscale")

    async def _upsample_image_impl(
        self,
        *,
        media_id: str,
        project_id: str,
        target_resolution: TargetResolution,
        out_path: Path,
        recaptcha_action: str = "IMAGE_GENERATION",
    ) -> AnyPath:
        """Upscale a platform-generated image to 2K/4K/8K via Flow's ``upsampleImage``.

        reCAPTCHA-gated (a Bearer-only call is 403-walled — REST is not viable),
        so this mints a fresh single-use token, POSTs, and decodes the synchronous
        ``{"encodedImage": <base64>}`` response (no async poll loop). Writes to
        ``out_path`` (or the configured cloud ``storage_uri``) and returns the
        target.

        ``project_id`` is the project that owns ``media_id`` — the live wire
        requires it inside ``clientContext`` (a minimal body 403s even with a
        valid token; confirmed by live smoke). The request is validated BEFORE the
        reCAPTCHA mint so malformed ids fail fast without spending a token.

        4K is Ultra-tier-gated: a 403 on a 4K request surfaces as
        :class:`UpscaleUnavailableError` (exit 22, never auto-retried) rather than
        :class:`WafRejectionError` — both are HTTP 403 on the wire, disambiguated
        by the requested resolution. A 403 on a 2K request stays a WAF rejection.

        The ~5 MB ``encodedImage`` base64 is NEVER logged; it is capped before
        decode, validated by magic bytes, and dropped promptly after decode.
        """
        # Construct (and validate media_id/project_id) BEFORE minting — fail fast.
        base_req = UpsampleImageRequest(
            media_id=media_id,
            project_id=project_id,
            target_resolution=target_resolution,
        )
        logger.info(
            "image.upscale_started",
            media_id=media_id,
            resolution=target_resolution.name,
        )

        migrated = functools.partial(
            self._migrated_image_upscale,
            project_id=project_id,
            media_id=media_id,
            target_resolution=target_resolution,
            out_path=out_path,
        )
        route = self.served_route(prefer_migrated=False)
        if route == "blocked":
            raise_if_migrated(self._page, at="image_upscale_flow_host_kill_switch")
        if route == "migrated":
            return await migrated()
        # Image upscale is planned direct and may have launched headless (#1592); the labs
        # path was never measured headless, so it keeps the headed launch it had before.
        await self._relaunch_for_ui(VisibilitySetting(self.settings.browser_visibility))

        try:
            token = await self._mint_recaptcha_token(recaptcha_action)
        except FlowHostMigratedError:
            if self.served_route(prefer_migrated=True) != "migrated":
                raise
            return await migrated()
        req: UpsampleImageRequest = _dc_replace(base_req, recaptcha_token=token)
        session_id = f";{int(time.time() * 1000)}"
        try:
            resp = await self._post_json(
                routes.UPSAMPLE_IMAGE,
                build_upsample_image_body(req, session_id=session_id),
                route_name="upsampleImage",
                billed=True,
            )
        except WafRejectionError as exc:
            # A 403 on a 4K request is almost certainly the Ultra-tier gate, not a
            # WAF/fingerprint block. Surface the distinct error (exit 22) so callers
            # can branch on "upgrade your plan" — and crucially, NEVER auto-retry it
            # (a retry only inflates per-profile WAF heat and never succeeds).
            if target_resolution is not TargetResolution.RES_2K:
                raise UpscaleUnavailableError(
                    detail=(
                        f"{target_resolution.label} upscale rejected (HTTP 403) — "
                        "requires a Flow Ultra subscription"
                    ),
                    status=403,
                    instance=_make_instance(),
                    route="upsampleImage",
                ) from exc
            raise

        image_bytes = _decode_upsample_response(resp)
        del resp  # drop the multi-MB payload promptly
        logger.info(
            "image.upscale_completed",
            media_id=media_id,
            resolution=target_resolution.name,
            bytes=len(image_bytes),
        )

        target = self._write_target(out_path)
        target = adjust_key_extension(target, image_bytes)
        await write_asset_async(target, image_bytes)
        return target

    async def _migrated_image_upscale(
        self,
        *,
        project_id: str,
        media_id: str,
        target_resolution: TargetResolution,
        out_path: Path,
    ) -> AnyPath:
        """flow.google.com: ``SPrCad`` over direct HTTP where the route allows it (#1592),
        else the image's download menu."""
        if self._image_upscale_is_direct(target_resolution):
            image_bytes = await self._image_upscale_through_retry(
                project_id, media_id, target_resolution
            )
        else:
            image_bytes = await self._image_upscale_via_menu(
                project_id, media_id, target_resolution
            )
        target = self._write_target(out_path)
        target = adjust_key_extension(target, image_bytes)
        await write_asset_async(target, image_bytes)
        logger.info(
            "image.upscale_completed",
            media_id=media_id,
            resolution=target_resolution.name,
            bytes=len(image_bytes),
            route=self.upscale_route.value,
        )
        return target

    def _image_upscale_is_direct(self, target_resolution: TargetResolution) -> bool:
        """Decided from the settings alone; a transport without the direct path is the menu."""
        if not hasattr(type(self.transport), "upscale_image_direct"):
            return False
        from gflow_cli.api.transports.direct_http._route import image_upscale_route

        scale = target_resolution.label.lower()
        return image_upscale_route(scale) is Route.DIRECT

    async def _image_upscale_via_menu(
        self, project_id: str, media_id: str, target_resolution: TargetResolution
    ) -> bytes:
        from gflow_cli.api.transports.migrated_upscale import upscale_image_migrated

        page = await self._checkout_page()
        try:
            return await upscale_image_migrated(
                page,
                project_id=project_id,
                media_id=media_id,
                target_resolution=target_resolution,
            )
        finally:
            self._checkin_page(page)

    async def _image_upscale_through_retry(
        self, project_id: str, media_id: str, target_resolution: TargetResolution
    ) -> bytes:
        """``SPrCad`` through the refusal retry loop; its UI step is the download menu.

        A request Flow refuses before upscaling anything (any 4K or 8K refusal, or gRPC 3) goes
        to the menu, which reads what the account offers (4K and 8K direct were measured once);
        a 2K refused with a named reason is final. An error from the retry loop's own menu step
        propagates.
        """
        from gflow_cli.api.transports.direct_http._image_upscale import (
            IMAGE_REFUSED_BEFORE_UPSCALE,
        )

        async def menu() -> bytes:
            self.upscale_route = Route.UI
            return await self._image_upscale_via_menu(project_id, media_id, target_resolution)

        async def direct(before: BeforeSubmit | None) -> bytes:
            self.upscale_route = Route.DIRECT
            return await cast("DirectHttpTransport", self.transport).upscale_image_direct(
                project_id=project_id,
                media_id=media_id,
                resolution=target_resolution,
                on_before_submit=before,
            )

        setting = VisibilitySetting(self.settings.browser_visibility)
        if setting is VisibilitySetting.AUTO:
            # Headless was refused on one account while headed passed, in the page and over
            # direct HTTP alike (spike 2026-12-08): the retry and the menu run headed.
            setting = VisibilitySetting.HEADED
        try:
            return await run_with_retry(
                cast("RetryHost", self), direct=direct, ui=menu, setting=setting
            )
        except UpscaleUnavailableError as exc:
            if exc.route != IMAGE_REFUSED_BEFORE_UPSCALE or self.upscale_route is Route.UI:
                raise
            logger.info("direct.fallback_to_ui", reason=exc.detail)
            await self._relaunch_for_ui(setting)
            return await menu()
        except WafRejectionError as exc:
            if exc.next_action == "wait" and self.upscale_route is Route.DIRECT:
                exc.remediation_hint = _image_refusal_hint(setting)
            raise

    async def _relaunch_for_ui(self, setting: VisibilitySetting) -> None:
        """Relaunch at the UI path's own visibility, as the retry loop's UI step does."""
        ui_visibility = plan_visibility(setting, (Route.UI,))
        host = cast("RetryHost", self)
        if host.visibility != ui_visibility:
            await host.relaunch(ui_visibility)

    async def upsample_video(
        self,
        *,
        media_id: str,
        project_id: str,
        scale: str | None = DEFAULT_VIDEO_SCALE,
        out_path: Path,
    ) -> AnyPath:
        """Upscale or export a platform-generated video to 4k, 1080p, 720p, or 270p GIF.

        A catalogued clip goes over direct HTTP (:func:`upscale_source`); anything else
        drives the clip's download menu. There is no labs.google route for this, so
        ``GFLOW_CLI_FLOW_HOST=labs.google`` (the kill switch) refuses it with exit 36.

        ``scale=None`` is the default rule (#1344): 1080p (direct for a catalogued clip),
        else 720p, else the 270p GIF, the first the menu lists enabled; the
        file is then named ``<media_id>_<scale>`` in ``out_path``'s directory and
        :attr:`upscale_scale` names the scale exported.
        """
        if self.served_route(prefer_migrated=True) != "migrated":
            raise FlowHostMigratedError(
                detail=(
                    "video upscale is driven only on flow.google.com (there is no "
                    "labs.google route for it), and GFLOW_CLI_FLOW_HOST=labs.google "
                    "switched that host off"
                ),
                remediation_hint=(
                    "Unset GFLOW_CLI_FLOW_HOST (or set it to auto / flow.google.com) "
                    "to export the video through flow.google.com."
                ),
            )

        logger.info(
            "video.upscale_started",
            media_id=media_id,
            scale=scale or "default",
        )
        try:
            self.upscale_scale = (scale or DEFAULT_VIDEO_SCALE).strip().lower()
            source = self._direct_upscale_source(media_id, self.upscale_scale)
            if source is None:
                self.upscale_route = Route.UI
                video_bytes = await self._upscale_via_menu(project_id, media_id, scale)
            else:
                video_bytes = await self._default_upscale_through_retry(project_id, source, scale)
            out_path = upscale_out_path(out_path, media_id, scale, self.upscale_scale)
            target = self._write_target(out_path)
            await write_asset_async(target, video_bytes)
            logger.info(
                "video.upscale_completed",
                media_id=media_id,
                scale=self.upscale_scale,
                bytes=len(video_bytes),
            )
            return target
        except Exception as exc:
            await self._raise_with_incident(exc, phase="video_upscale")

    async def _upscale_via_menu(
        self,
        project_id: str,
        media_id: str,
        scale: str | None,
        default_scales: tuple[str, ...] | None = None,
    ) -> bytes:
        """The clip's download menu on a checked-out page (every scale; #1338's exit 22)."""
        from gflow_cli.api.transports.migrated_video_upscale import upscale_video_migrated

        def exported(chosen: str) -> None:
            self.upscale_scale = chosen

        page = await self._checkout_page()
        try:
            return await upscale_video_migrated(
                page,
                project_id=project_id,
                media_id=media_id,
                scale=scale,
                on_scale=exported,
                default_scales=default_scales,
            )
        finally:
            self._checkin_page(page)

    async def _default_upscale_through_retry(
        self, project_id: str, source: UpscaleSource, scale: str | None
    ) -> bytes:
        """The direct upscale; a refused submit goes to the menu unless 1080p was asked for.

        Only Flow refusing the ``p0UkFb`` submit itself continues (#1344): nothing was
        accepted or rendered, and the menu offers the clip's other scales (with no scale),
        picks the clip's own 720p item, or reads 4K's quote and availability (4K direct is
        unmeasured). An explicit 1080p refusal is final (exit 22, the menu would not list
        it either). With no scale, two refused attempts (exit 10, not charged) also go to the
        menu (#1911): the account measured in #1573 was refused every ``p0UkFb`` while its
        menu did not list 1080p, so that menu may pick only 720p or the 270p GIF. A render
        that failed after Flow accepted it and an error from the retry loop's own menu step
        propagate unchanged.
        """
        from gflow_cli.api.transports.direct_http._upscale import REFUSED_BEFORE_RENDER

        refusal: GFlowError
        try:
            return await self._upscale_through_retry(project_id, source, scale)
        except UpscaleUnavailableError as exc:
            if (scale is not None and source.scale == "1080p") or self.upscale_route is Route.UI:
                raise
            if exc.route != REFUSED_BEFORE_RENDER:
                raise
            refusal = exc
        except WafRejectionError as exc:
            refused_twice = exc.charged == "no" and exc.next_action == "wait"
            if scale is not None or self.upscale_route is Route.UI or not refused_twice:
                raise
            refusal = exc
        return await self._menu_after_refusal(project_id, source.media_id, scale, refusal)

    async def _menu_after_refusal(
        self, project_id: str, media_id: str, scale: str | None, refusal: GFlowError
    ) -> bytes:
        """The download menu after a refused direct upscale; its errors are chained to it.

        After two unusual-activity refusals (#1911) the menu is a best effort for a smaller
        scale: a UI that cannot start, or a menu with no 720p or 270p, re-raises the refusal
        with its cooldown hint rather than exit 28 or exit 22.
        """
        twice_refused = isinstance(refusal, WafRejectionError)
        logger.info(
            "video.upscale_default_falls_back_to_menu",
            media_id=media_id,
            scale=scale or "default",
            reason=refusal.detail,
        )
        try:
            await self._relaunch_for_ui(self._menu_setting(scale))
        except (RelaunchFailed, UiModeUnavailableError) as launch_err:
            if twice_refused:
                raise refusal from launch_err
            raise
        self.upscale_route = Route.UI
        try:
            return await self._upscale_via_menu(
                project_id, media_id, scale, _AFTER_REFUSAL_SCALES if twice_refused else None
            )
        except UpscaleUnavailableError as menu_err:
            if twice_refused:
                raise refusal from menu_err
            raise menu_err from refusal
        except GFlowError as menu_err:
            raise menu_err from refusal

    def _direct_upscale_source(self, media_id: str, scale: str) -> UpscaleSource | None:
        """The catalogued source for a direct upscale, or ``None`` for the menu.

        Decided from the local catalog before any page work; a transport without the direct
        path, a scale or clip the route does not send direct, or an unreadable catalog goes
        to the menu.
        """
        if not hasattr(type(self.transport), "upscale_video_direct"):
            return None
        from gflow_cli.api.transports.direct_http._upscale import upscale_source

        row = upscale_catalog_row(self.settings, self.profile_dir, media_id)
        return upscale_source(media_id, scale, row)

    async def _upscale_through_retry(
        self, project_id: str, source: UpscaleSource, scale: str | None
    ) -> bytes:
        """``p0UkFb`` through the refusal retry loop; its UI step is the download menu."""

        def transport() -> DirectHttpTransport:
            return cast("DirectHttpTransport", self.transport)  # re-read: a relaunch replaces it

        async def menu() -> bytes:
            self.upscale_route = Route.UI
            return await self._upscale_via_menu(project_id, source.media_id, scale)

        self.upscale_route = Route.DIRECT
        setting = self._menu_setting(scale)
        try:
            return await run_with_retry(
                cast("RetryHost", self),
                direct=lambda before: transport().upscale_video_direct(
                    project_id=project_id, source=source, on_before_submit=before
                ),
                ui=menu,
                setting=setting,
            )
        except WafRejectionError as exc:
            # A post-accept refusal reads reconcile; a refused menu keeps its own hint.
            if exc.next_action == "wait" and self.upscale_route is Route.DIRECT:
                exc.remediation_hint = _video_refusal_hint(setting, source.scale)
            raise

    def _menu_setting(self, scale: str | None) -> VisibilitySetting:
        """The retry loop's visibility setting: the download menu at 720p, 270p and 4K is a
        measured headless surface (``HEADLESS_UI_SURFACES``, #1554), so under ``auto`` its
        fallback stays headless; 1080p and the default rule keep the headed menu."""
        setting = VisibilitySetting(self.settings.browser_visibility)
        if setting is VisibilitySetting.AUTO and (scale or "").lower() in _HEADLESS_MENU_SCALES:
            return VisibilitySetting.HEADLESS
        return setting

    async def extend_video_migrated(  # noqa: PLR0913
        self,
        *,
        media_id: str | None = None,
        source_video: Path | None = None,
        project_id: str,
        prompt: str,
        aspect: str | None = None,
        duration: int | None = None,
        reference_images: tuple[Path, ...] = (),
        out_path: Path,
        output_root: Path | None = None,
        on_started: ExtendStartedCallback | None = None,
        on_checkpoint: GenerationCheckpointObserver | None = None,
        poll_timeout_s: float = 900.0,
        max_credits: int | None = None,
    ) -> tuple[ExtendOutcome, AnyPath | None]:
        """One extend segment through Flow's own UI on flow.google.com. Costs credits.

        Extends either an existing Flow ``media_id`` in ``project_id`` or a local
        ``source_video`` uploaded into it, with an optional ``duration`` (3-10 s), ``0-3``
        ``reference_images``, and ``max_credits`` enforced against Flow's pre-submit quote.
        The caller owns the project, so it is created only after the inputs are valid.
        The page mints and sends ``fZytfe`` itself; see
        :mod:`gflow_cli.api.transports.migrated_extend`. Returns the outcome and the
        written mp4 (``None`` when the generation did not finish).
        """
        from gflow_cli.api.transports.migrated_composer import attach_submit_evidence
        from gflow_cli.api.transports.migrated_extend import (
            require_migrated_host,
            run_extend,
            validate_extend_inputs,
        )

        require_migrated_host(self.served_route(prefer_migrated=True))
        await validate_extend_inputs(
            media_id=media_id,
            source_video=source_video,
            duration=duration,
            reference_images=reference_images,
            max_credits=max_credits,
        )
        try:
            page = await self._checkout_page()
            try:
                outcome = await run_extend(
                    page,
                    project_id=project_id,
                    media_id=media_id,
                    source_video=source_video,
                    prompt=prompt,
                    aspect=aspect,
                    duration=duration,
                    reference_images=reference_images,
                    max_credits=max_credits,
                    poll_timeout_s=poll_timeout_s,
                    on_started=on_started,
                    on_checkpoint=on_checkpoint,
                )
            finally:
                self._checkin_page(page)
            if outcome.video is None:
                return outcome, None
            try:
                if output_root is not None and not self.settings.storage_uri:
                    # Re-verify staging confinement after extend finishes (#2066).
                    try:
                        ensure_output_parent(out_path, output_root=output_root)
                    except ConfigurationError as exc:
                        exc.next_action = "reconcile"  # extended already: a rerun bills again
                        mark_possibly_billed(exc)
                        raise
                    except OSError as exc:
                        raise ConfigurationError(
                            detail=(
                                "Could not write the output file "
                                f"({exc.strerror or type(exc).__name__})"
                            ),
                            remediation_hint=(
                                "Point --out (or GFLOW_CLI_OUTPUT_DIR / GFLOW_CLI_STORAGE_URI) "
                                "at a location this process can write. "
                                "The asset is still in the Flow project."
                            ),
                            charged="maybe",
                            next_action="reconcile",
                        ) from exc
                target = self._write_target(out_path)
                await write_asset_async(target, outcome.video)
            except Exception as exc:
                # The extension exists on Flow: name it, so a retry does not bill it (#1761).
                attach_submit_evidence(
                    exc,
                    quoted_credits=outcome.quoted_credits,
                    started_ids=[outcome.record.media_id],
                )
                raise
            return outcome, target
        except Exception as exc:
            if isinstance(exc, WafRejectionError) and self.headless:
                # #1554: never retried here (the page may have sent a billed submit), but a
                # headless page may score lower than a headed one, so say how to try that.
                exc.remediation_hint += (
                    " This run used a headless browser; a headed one may score higher: "
                    "retry with --browser-visibility headed (MCP browser_visibility='headed')."
                )
            await self._raise_with_incident(exc, phase="video_extend")

    def _require_migrated_for_layers(self, feature: str) -> None:
        if self.served_route(prefer_migrated=True) == "migrated":
            return
        raise FlowHostMigratedError(
            detail=(
                f"{feature} is supported only on flow.google.com, and "
                "GFLOW_CLI_FLOW_HOST=labs.google switched that host off"
            ),
            remediation_hint="Unset GFLOW_CLI_FLOW_HOST (or set flow.google.com) and re-run.",
            charged="no",
        )

    @staticmethod
    def _labs_only_refusal(feature: str) -> Callable[[str], GFlowError | None]:
        def check(reason: str) -> GFlowError | None:
            if reason not in {"flow_host_labs", "served_labs"}:
                return None
            return FlowHostMigratedError(
                detail=f"gflow cannot drive {feature} yet when Flow serves labs.google ({reason}).",
                remediation_hint="Use an account served flow.google.com without labs fallback.",
                charged="no",
            )

        return check

    async def _resolve_layer_input_id(self, project_id: str, item: Path | str) -> str:
        if not isinstance(item, Path):
            return item
        ref = await self._upload_reference_in_place(project_id, item, headless_auto=True)  # type: ignore[attr-defined]
        if ref is None:
            raise FlowHostMigratedError(
                detail="gflow cannot upload an image in place yet when Flow serves labs.google.",
                remediation_hint="Use flow.google.com and re-run.",
                charged="no",
            )
        return ref.name

    async def _run_layer_op(
        self,
        *,
        direct_attr: str,
        feature: str,
        direct_fn: Callable[[BeforeSubmit | None], Awaitable[Any]],
        page_fn: Callable[[Page], Awaitable[Any]],
    ) -> Any:
        async def in_page() -> Any:
            page = await self._checkout_page()
            try:
                return await page_fn(page)
            finally:
                self._checkin_page(page)

        if not hasattr(type(self.transport), direct_attr):
            return await in_page()
        setting = VisibilitySetting(self.settings.browser_visibility)
        fallback_setting = (
            VisibilitySetting.HEADLESS if setting is VisibilitySetting.AUTO else setting
        )
        return await run_with_retry(
            cast("RetryHost", self),
            direct=direct_fn,
            ui=in_page,
            setting=fallback_setting,
            no_ui_fallback=self._labs_only_refusal(feature),
        )

    async def decompose_image_layers(
        self,
        source: Path | str,
        *,
        project_id: str,
        prompt: str | None = None,
        out_dir: Path,
    ) -> DecomposeLayersResult:
        """Split a local image or project media ID into aligned raster layers (``b7qELb``)."""
        self._require_migrated_for_layers("image layer decomposition")
        try:
            # Before any upload or billed call: a folder that cannot be made fails for free.
            await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
            source_id = await self._resolve_layer_input_id(project_id, source)
            from gflow_cli.api.transports.migrated_image_layers import (
                decompose_image_layers_in_page,
            )

            return await self._run_layer_op(
                direct_attr="decompose_image_layers_direct",
                feature="image layer decomposition",
                direct_fn=lambda before: cast(
                    "DirectHttpTransport", self.transport
                ).decompose_image_layers_direct(
                    project_id=project_id,
                    source_media_id=source_id,
                    prompt=prompt,
                    out_dir=out_dir,
                    on_before_submit=before,
                ),
                page_fn=lambda page: decompose_image_layers_in_page(
                    page,
                    project_id=project_id,
                    source_media_id=source_id,
                    prompt=prompt,
                    out_dir=out_dir,
                ),
            )
        except Exception as exc:
            await self._raise_with_incident(exc, phase="image_layers")

    async def generate_svg_layers(  # noqa: PLR0913
        self,
        prompt: str,
        *,
        project_id: str,
        aspect: Aspect | None = None,
        base_image: Path | str | None = None,
        references: tuple[Path | str, ...] = (),
        out_dir: Path,
        embed: bool = False,
    ) -> LayeredSvgResult:
        """Generate a layered SVG from prompt and optional base/ref images (``NY6MHc``)."""
        validate_svg_image_count(base_image, references)
        self._require_migrated_for_layers("layered SVG generation")
        resolved_aspect = aspect
        if resolved_aspect is None:
            resolved_aspect = (
                infer_aspect_for_image(base_image)
                if isinstance(base_image, Path)
                else Aspect.LANDSCAPE
            )
        elif resolved_aspect not in SVG_MEASURED_ASPECTS:
            offered = ", ".join(ASPECT_TO_CLI[a] for a in sorted(SVG_MEASURED_ASPECTS))
            raise ConfigurationError(
                detail=(
                    f"image svg aspect {ASPECT_TO_CLI[resolved_aspect]!r} is not supported; "
                    f"choose from: {offered}"
                ),
                remediation_hint=f"Pass one of {offered}; nothing was sent.",
                charged="no",
                retryable=False,
            )
        try:
            await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
            base_id = (
                await self._resolve_layer_input_id(project_id, base_image)
                if base_image is not None
                else None
            )
            resolved_refs: list[str] = []
            for ref in references:
                resolved_refs.append(await self._resolve_layer_input_id(project_id, ref))
            ref_ids = tuple(resolved_refs)
            from gflow_cli.api.transports.migrated_image_layers import (
                generate_svg_layers_in_page,
            )

            return await self._run_layer_op(
                direct_attr="generate_svg_layers_direct",
                feature="layered SVG generation",
                direct_fn=lambda before: cast(
                    "DirectHttpTransport", self.transport
                ).generate_svg_layers_direct(
                    project_id=project_id,
                    prompt=prompt,
                    aspect=resolved_aspect,
                    base_media_id=base_id,
                    reference_media_ids=ref_ids,
                    out_dir=out_dir,
                    embed=embed,
                    on_before_submit=before,
                ),
                page_fn=lambda page: generate_svg_layers_in_page(
                    page,
                    project_id=project_id,
                    prompt=prompt,
                    aspect=resolved_aspect,
                    base_media_id=base_id,
                    reference_media_ids=ref_ids,
                    out_dir=out_dir,
                    embed=embed,
                ),
            )
        except Exception as exc:
            await self._raise_with_incident(exc, phase="image_svg")
