"""The direct transport's routes, read from the settings.

One copy for both readers: the pre-launch plan (``_cli_helpers``) and the transport's run-time
checks call these, so the planned visibility always matches what the transport does.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from gflow_cli.api import flow_wire
from gflow_cli.api.generation_route import (
    Route,
    choose_image_route,
    choose_image_upscale_route,
    choose_upscale_route,
    choose_video_route,
    direct_can_serve,
    video_target,
)
from gflow_cli.api.image import ImageRef
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.video import Mode
from gflow_cli.config import UiMode, get_settings, resolve_ui_mode
from gflow_cli.errors import ConfigurationError

if TYPE_CHECKING:
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.video import GenerateVideoRequest


def environment_reason() -> str | None:
    """Why no request may go direct in this environment, or ``None`` when one may."""
    if get_settings().flow_host == "labs.google":
        return "flow_host_labs"
    if flow_wire.proxy_configured():
        return "proxy_configured"
    return None


def image_shape_direct(request: GenerateImageRequest) -> bool:
    """Whether ``request``'s shape may go direct, whatever the environment; the agentic UI
    mode (request or setting) is the UI."""
    return direct_can_serve(request) and resolve_ui_mode(request.ui_mode) is not UiMode.AGENTIC


def image_route(request: GenerateImageRequest) -> Route:
    """The route for ``request``: its shape, then the environment."""
    if not image_shape_direct(request):
        return Route.UI
    return choose_image_route(
        request, flow_host=get_settings().flow_host, proxy_configured=flow_wire.proxy_configured()
    )


def direct_only(request: GenerateImageRequest) -> bool:
    """True when only the direct route can send ``request``: a measured shape with an image
    reference outside the project, which the composer's project-scoped picker cannot select
    (#933), or one with no caption, which the composer refuses (#1906)."""
    return image_shape_direct(request) and any(
        not r.in_project
        or not r.display_name
        or (request.model is ImageModel.BELUGA_THINKING_MED and not r.display_name.strip())
        for r in request.refs
    )


def direct_only_refusal(reason: str) -> ConfigurationError | None:
    """The error for a :func:`direct_only` request the direct route did not send, in place
    of a UI fallback that would exit 36 and hide ``reason``. ``None`` under
    ``GFLOW_CLI_FLOW_HOST=labs.google`` or when Flow served labs, where the labs driver
    references any media id."""
    if reason in {"flow_host_labs", "served_labs"}:
        return None
    return ConfigurationError(
        detail=(
            "An image from another project, or one with no caption, is referenced only over "
            "direct HTTP, which "
            f"could not start ({reason}); nothing was sent."
        ),
        remediation_hint=(
            "Fix the cause named above (for example unset the proxy, or renew the session "
            "with `gflow auth renew`); an image from another project, or an uncaptioned one from "
            "this --project, can also be passed as its local file with --ref."
        ),
        charged="no",
        retryable=False,
    )


# Stands in for a not-yet-uploaded file when the request is routed as if it were uploaded.
_UPLOADED_STAND_IN = "00000000-0000-4000-8000-000000000000"


def local_file_refs_only(request: GenerateImageRequest) -> bool:
    """True when local reference files are the request's only reason for the UI path.

    Every reference comes from a local file: a new file in ``ref_paths``, or a file the
    catalog holds in this project, resolved to an in-project ref that keeps its
    ``local_path``. Each is replaced by the shape an upload produces (an in-project,
    captioned ref with no file) and that request must route direct, so the direct rules for
    references still apply. No character. Measured headless with exactly one local file and
    nano2 (#1554); several files, or another model, keep the headed UI.
    """
    if request.model is not ImageModel.NARWHAL:
        return False
    if len(request.refs) + len(request.ref_paths) != 1 or request.reference_entity_names:
        return False
    if request.reference_entities or not all(r.local_path and r.in_project for r in request.refs):
        return False
    uploaded = tuple(
        ImageRef(name=r.name, display_name=r.display_name or "file", in_project=True)
        for r in request.refs
    ) + tuple(
        ImageRef(name=_UPLOADED_STAND_IN, display_name="file", in_project=True)
        for _ in request.ref_paths
    )
    return image_route(replace(request, ref_paths=(), refs=uploaded)) is Route.DIRECT


def video_route(request: GenerateVideoRequest) -> Route:
    """The route for ``request``. The request carries its effective credit cap (callers
    resolve ``GFLOW_CLI_MAX_CREDITS`` into it), so a capped video routes to the UI, where
    Flow's quote is read."""
    if resolve_ui_mode(request.ui_mode) is UiMode.AGENTIC:
        return Route.UI
    return choose_video_route(
        request,
        flow_host=get_settings().flow_host,
        proxy_configured=flow_wire.proxy_configured(),
        effective_max_credits=request.max_credits,
    )


def cap_is_the_only_ui_reason(request: GenerateVideoRequest) -> bool:
    """True for a credit-capped text-to-video whose uncapped request routes direct.

    A cap sends a video to the UI, where Flow's quote is read; when nothing else would, the
    run is the measured headless capped-text-to-video surface (#1554).
    """
    if request.mode is not Mode.T2V or request.max_credits is None:
        return False
    uncapped = replace(request, max_credits=None)
    # An explicit measured key: a bare t2v's key is the account's selection, read on the page.
    return video_target(uncapped) is not None and video_route(uncapped) is Route.DIRECT


def one_local_reference_r2v(request: GenerateVideoRequest) -> bool:
    """True for a reference-to-video from exactly one local image and nothing else: no
    saved asset, character, voice or ``@`` mention, one output, the classic arm, a host
    other than an explicit labs.google. The measured headless r2v surface (#1554)."""
    return (
        request.mode is Mode.R2V
        and len(request.reference_images) == 1
        and not (request.ref_names or request.reference_entities)
        and not (request.reference_entity_names or request.reference_audio)
        and request.count == 1
        and "@" not in request.prompt  # any "@" may be a mention; an e-mail address errs headed
        and resolve_ui_mode(request.ui_mode) is not UiMode.AGENTIC
        and get_settings().flow_host != "labs.google"
    )


def headless_video_surface(request: GenerateVideoRequest) -> str | None:
    """The measured headless video UI surface ``request`` runs on, if any (#1554)."""
    if cap_is_the_only_ui_reason(request):
        return "video t2v capped"
    return "video r2v" if one_local_reference_r2v(request) else None


def upscale_route(scale: str, catalog_row: object | None) -> Route:
    """The route a video upscale takes, from the local catalog row and the settings."""
    settings = get_settings()
    return choose_upscale_route(
        scale,
        catalog_row,
        flow_host=settings.flow_host,
        proxy_configured=flow_wire.proxy_configured(),
        credit_capped=settings.max_credits is not None,
    )


def image_upscale_route(scale: str) -> Route:
    """The route an image upscale takes, from the settings alone (no catalog read)."""
    settings = get_settings()
    return choose_image_upscale_route(
        scale, flow_host=settings.flow_host, proxy_configured=flow_wire.proxy_configured()
    )
