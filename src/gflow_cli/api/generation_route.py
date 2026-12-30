"""Domain generation route predicates and measured allowlists.

This pure domain module determines whether an image, video, or upscale request can
safely be submitted directly over HTTP without driving the Flow user interface, and
plans the required browser visibility before any browser context is launched.
"""

from __future__ import annotations

from dataclasses import replace
from enum import StrEnum
from typing import TYPE_CHECKING, NamedTuple, cast

from gflow_cli.api.image import (
    ASPECT_TO_CLI,
    GenerateImageRequest,
)
from gflow_cli.api.image import (
    Aspect as ImageAspect,
)
from gflow_cli.api.image import (
    Model as ImageModel,
)
from gflow_cli.api.submit_policy import BrowserVisibility, VisibilitySetting
from gflow_cli.api.video import (
    I2V_DEFAULT_MODEL,
    EditVideoRequest,
    GenerateVideoRequest,
    Mode,
    VideoModel,
)
from gflow_cli.api.video import (
    Aspect as VideoAspect,
)
from gflow_cli.api.video_extend import ExtendVideoRequest
from gflow_cli.config import UiMode

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

__all__ = [
    "catalog_workflow_id",
    "IMAGE_WIRE_MODELS",
    "DIRECT_UPSCALE_SCALES",
    "MEASURED_VIDEO_KEYS",
    "VIDEO_FAMILY_MODELS",
    "VIDEO_RESOLUTION_ENUMS",
    "Route",
    "VideoWireTarget",
    "choose_image_route",
    "choose_image_upscale_route",
    "choose_upscale_route",
    "direct_upscale_allowed",
    "choose_video_route",
    "direct_can_serve",
    "missing_caption",
    "multi_ref_limit",
    "is_bare_t2v",
    "plan_visibility",
    "selected_video_request",
    "upscale_aspect_slot",
    "video_target",
]


class Route(StrEnum):
    """Destination transport route for a generation or upscale request."""

    DIRECT = "direct"
    UI = "ui"


class VideoWireTarget(NamedTuple):
    """Wire model identifier and aspect ratio slot index for direct video POST."""

    wire_key: str
    aspect_slot: int


#: Image models with measured wire bodies on flow.google.com.
IMAGE_WIRE_MODELS: dict[ImageModel, str] = {
    ImageModel.NARWHAL: "BELUGA",
    ImageModel.HARBOR_SEAL: "HARBOR_SEAL",
    ImageModel.GEM_PIX_2: "GEM_PIX_2",
    ImageModel.BELUGA_THINKING_MED: "BELUGA_THINKING_MED",
}
#: Image aspects with measured ``ogiZ0b`` wire codes on flow.google.com (#1967).
MEASURED_DIRECT_ASPECTS: frozenset[ImageAspect] = frozenset(
    {
        ImageAspect.PORTRAIT,
        ImageAspect.LANDSCAPE,
        ImageAspect.SQUARE,
        ImageAspect.LANDSCAPE_FOUR_THREE,
        ImageAspect.PORTRAIT_THREE_FOUR,
    }
)

#: Exact (model, mode, duration, resolution, aspect) tuples measured on flow.google.com.
MEASURED_VIDEO_KEYS: dict[
    tuple[VideoModel | None, Mode, int | None, str | None, VideoAspect],
    VideoWireTarget,
] = {
    (VideoModel.OMNI_1_2_FLASH, Mode.T2V, 4, "360p", VideoAspect.LANDSCAPE): VideoWireTarget(
        "macaron_cookie_t2v_4s_360p", 2
    ),
    (VideoModel.OMNI_1_2_FLASH, Mode.T2V, 4, "360p", VideoAspect.PORTRAIT): VideoWireTarget(
        "macaron_cookie_t2v_4s_360p", 1
    ),
    (VideoModel.VEO_3_1_LITE, Mode.I2V, None, None, VideoAspect.PORTRAIT): VideoWireTarget(
        "veo_3_1_i2v_lite", 1
    ),
}

#: The composer's ``videoModelFamilyId`` (``localStorage['flow-prompt-box-settings']``, spike
#: 2026-11-27-selected-video-model) per model. A family not listed keys nothing: the UI path.
VIDEO_FAMILY_MODELS: dict[str, VideoModel] = {"macaron_cookie": VideoModel.OMNI_1_2_FLASH}
#: The composer's ``videoResolution`` enum, as measured (4 is 360p); any other value is unmapped.
VIDEO_RESOLUTION_ENUMS: dict[int, str] = {4: "360p"}

#: Video upscale scales sent over direct HTTP on flow.google.com, any model or duration.
#: 1080p, 720p and 270p were measured (spike 2026-12-07); 4K (billed, Ultra only) goes direct
#: by decision, unmeasured, unless a credit cap needs the menu's quote.
DIRECT_UPSCALE_SCALES = frozenset({"4k", "1080p", "720p", "270p"})
#: Image upscale scales sent over direct HTTP (``SPrCad``) on flow.google.com. 2K was
#: measured (spike 2026-12-08); 4K and 8K (Ultra only; 8K is offered for Nano Banana 3 images)
#: were each measured once on 2026-12-09 on a contributor's Ultra account, at 0 credits.
DIRECT_IMAGE_UPSCALE_SCALES = frozenset({"2k", "4k", "8k"})
#: Several image references in one direct ``ogiZ0b``, per model: the measured aspects and
#: the most references, count 1 only. nano2: 2, 3 and 4 at 9:16 (#1906). nano3: 2 to 5 at
#: 3:4 (#2142); two captioned in-project refs also work at the other classic aspects.
_MULTI_REF_SHAPES = {
    ImageModel.NARWHAL: (ImageAspect.PORTRAIT, 4),
    ImageModel.BELUGA_THINKING_MED: (ImageAspect.PORTRAIT_THREE_FOUR, 5),
}
#: The ``p0UkFb`` item's aspect slot per catalogued aspect, both spellings; square is unmeasured.
#: The CLI name a user types for each image model, for messages.
_MODEL_NAMES = {
    ImageModel.HARBOR_SEAL: "nano2-lite",
    ImageModel.GEM_PIX_2: "nano-pro",
    ImageModel.BELUGA_THINKING_MED: "nano3",
    ImageModel.IMAGEN_3_5: "image4",
}
UPSCALE_ASPECT_SLOTS = {"16:9": 2, "landscape": 2, "9:16": 1, "portrait": 1}


def direct_can_serve(request: GenerateImageRequest) -> bool:
    """True only for an image request whose every wire slot is measured.

    T2I with BELUGA (Nano Banana 2.1), any of the 5 measured direct aspects
    (9:16, 16:9, 1:1, 4:3, 3:4; the 9 dropdown-only ratios route via UI, #1967),
    count 1-4, with one reference (an in-project image, captioned or not, or any
    image outside the project, #933/#1906) or one named character (count 1-4), or
    several distinct ones (:func:`multi_ref_limit`).
    BELUGA_THINKING_MED (Nano Banana 3) accepts count 1 at all five classic aspects
    with zero, one or two distinct captioned in-project references. It also accepts
    any single reference at 9:16 and 2 to 5 distinct captioned references at 3:4 (#2142).
    HARBOR_SEAL and GEM_PIX_2: portrait, count 1, with at most one reference
    (#1906, #1922, #2111, #2332); with GEM_PIX_2 it is from another project or
    uncaptioned.
    """
    return (
        request.model in IMAGE_WIRE_MODELS
        and request.aspect in MEASURED_DIRECT_ASPECTS
        and _model_shape_measured(request)
        and _characters_measured(request)
        and not request.ref_paths
        and not request.instructions
        and request.thinking_level is None
        # The pane's resolution radio rode the wire as Z9cAtf entry[17] on a UI run (#1985);
        # whether a direct body accepts it is NOT MEASURED, so an explicit one goes via the UI.
        and request.resolution is None
        and "@" not in request.prompt
        and request.ui_mode is not UiMode.AGENTIC
    )


def _model_shape_measured(request: GenerateImageRequest) -> bool:
    if len(request.refs) > 1:
        return multi_ref_limit(request) is None
    if request.model is ImageModel.NARWHAL:
        return True
    if request.count != 1 or request.reference_entities or request.reference_entity_names:
        return False
    if request.aspect is not ImageAspect.PORTRAIT:
        return (
            request.model is ImageModel.BELUGA_THINKING_MED
            and all(ref.in_project for ref in request.refs)
            and not missing_caption(request)
        )
    # Direct HTTP can reference a foreign image by ID (#933), or use a stand-in for a
    # missing caption (#1906). Only nano-pro keeps captioned in-project refs on the UI.
    return request.model is not ImageModel.GEM_PIX_2 or not any(
        ref.in_project and ref.display_name for ref in request.refs
    )


def missing_caption(request: GenerateImageRequest) -> bool:
    """Apply the same caption boundary to direct eligibility and composer fallback."""
    if request.model is ImageModel.BELUGA_THINKING_MED:
        return any(not (ref.display_name or "").strip() for ref in request.refs)
    return any(not ref.display_name for ref in request.refs)


def multi_ref_limit(request: GenerateImageRequest) -> str | None:
    """The measured limit several image references break, or ``None`` (#1906, #2142):
    distinct, captioned references, count 1, in a shape of ``_MULTI_REF_SHAPES``."""
    refs = request.refs
    if len(refs) < 2:  # noqa: PLR2004 - one reference has its own rules
        return None
    shape = _MULTI_REF_SHAPES.get(request.model)
    if shape is None:
        name = _MODEL_NAMES.get(request.model, request.model.value)
        return f"several image references with {name} (nano2 or nano3 only)"
    aspect, most = shape
    if len(refs) > most:
        return f"more than {most} image references"
    if request.count != 1:
        return "several image references with a count above 1"
    if reason := _multi_ref_aspect_limit(request, aspect):
        return reason
    if len({ref.name.lower() for ref in refs}) != len(refs):
        return "the same image reference twice"
    if not all(ref.display_name for ref in request.refs):
        # The stand-in caption was measured with a single reference only.
        return "several image references with an uncaptioned one"
    return None


def _multi_ref_aspect_limit(request: GenerateImageRequest, measured: ImageAspect) -> str | None:
    if request.aspect is measured:
        return None
    refs = request.refs
    if (
        request.model is not ImageModel.BELUGA_THINKING_MED
        or len(refs) != 2
        or request.aspect not in MEASURED_DIRECT_ASPECTS
    ):
        asked, supported = ASPECT_TO_CLI[request.aspect], ASPECT_TO_CLI[measured]
        return f"several image references at {asked} ({supported} only)"
    if not all(ref.in_project for ref in refs):
        return "two image references that are not both in this project"
    if missing_caption(request):
        return "two image references with a blank caption"
    return None


def _characters_measured(request: GenerateImageRequest) -> bool:
    ids, names = request.reference_entities, request.reference_entity_names
    if not ids and not names:
        return True
    return len(ids) <= 1 and len(names) == 1 and bool(names[0]) and not request.refs


def choose_image_route(
    request: GenerateImageRequest,
    *,
    flow_host: str,
    proxy_configured: bool,
) -> Route:
    """Decide whether an image generation request can be served directly over HTTP."""
    if not direct_can_serve(request):
        return Route.UI
    if not _is_environment_supported(flow_host=flow_host, proxy_configured=proxy_configured):
        return Route.UI
    return Route.DIRECT


def _is_environment_supported(*, flow_host: str, proxy_configured: bool) -> bool:
    return flow_host != "labs.google" and not proxy_configured


def _has_credit_cap(effective_max_credits: int | None, request_cap: int | None) -> bool:
    return effective_max_credits is not None or request_cap is not None


def _has_video_references(request: GenerateVideoRequest) -> bool:
    return bool(
        request.reference_images
        or request.ref_names
        or request.reference_entities
        or request.reference_entity_names
        or request.reference_audio is not None
    )


def _has_end_frame(request: GenerateVideoRequest) -> bool:
    return bool(
        request.end_image
        or request.end_image_ref_name
        or request.end_image_ref_id
        or request.end_image_ref_display_name
    )


def _resolve_video_model(request: GenerateVideoRequest) -> VideoModel | None:
    if request.mode == Mode.I2V:
        # A local start frame only: an in-project one carries no bytes for the crop box.
        if request.start_image is None or _has_end_frame(request):
            return None
        return request.model if request.model is not None else I2V_DEFAULT_MODEL
    if request.mode == Mode.T2V:
        return request.model
    return None


def _single_plain_clip(request: GenerateVideoRequest) -> bool:
    return (
        request.count == 1
        and not _has_video_references(request)
        and request.ui_mode is not UiMode.AGENTIC
    )


def video_target(request: GenerateVideoRequest) -> VideoWireTarget | None:
    """The measured wire key and aspect slot for ``request``'s shape, or ``None`` (the UI path).

    Shape only: one clip, no references, not the agentic UI, an i2v start frame that is a
    local file, and an exact measured tuple. The host, the proxy and the credit cap are the
    caller's (:func:`choose_video_route`).
    """
    if not _single_plain_clip(request):
        return None
    model = _resolve_video_model(request)
    if model is None:
        return None
    return MEASURED_VIDEO_KEYS.get(
        (model, request.mode, request.duration, request.resolution, request.aspect)
    )


def is_bare_t2v(request: GenerateVideoRequest) -> bool:
    """A one-clip t2v with no model: its key is the account's selection, read after launch."""
    return request.mode is Mode.T2V and request.model is None and _single_plain_clip(request)


def _int_field(selection: Mapping[str, object], name: str) -> int | None:
    value = selection.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def selected_video_request(
    request: GenerateVideoRequest, selection: Mapping[str, object]
) -> GenerateVideoRequest | None:
    """``request`` with the model, duration and resolution the account's selection names.

    ``selection`` is the composer's saved picker state (``flow-prompt-box-settings``). A
    duration or resolution the request sets explicitly wins, as it does in Flow's UI. An
    unmapped family or resolution enum, or a combination the request rejects (a duration the
    model does not allow), resolves to ``None``; whether the result is measured is
    :func:`video_target`'s decision, the single lookup.
    """
    family = selection.get("videoModelFamilyId")
    model = VIDEO_FAMILY_MODELS.get(family) if isinstance(family, str) else None
    resolution_enum = _int_field(selection, "videoResolution")
    resolution = request.resolution or (
        None if resolution_enum is None else VIDEO_RESOLUTION_ENUMS.get(resolution_enum)
    )
    if model is None or resolution is None:
        return None
    duration = request.duration
    if duration is None:
        duration = _int_field(selection, "videoDuration")
    try:
        selected: GenerateVideoRequest = replace(
            request, model=model, duration=duration, resolution=resolution
        )
    except ValueError:
        return None
    return selected


def choose_video_route(
    request: GenerateVideoRequest | ExtendVideoRequest | EditVideoRequest,
    *,
    flow_host: str,
    proxy_configured: bool,
    effective_max_credits: int | None,
) -> Route:
    """Decide whether a video generation request can be served directly over HTTP.

    The caller must resolve any environment or profile credit caps before calling.
    An unresolvable credit cap must be passed as an explicit cap (route UI), never as "no cap".
    """
    if not _is_environment_supported(flow_host=flow_host, proxy_configured=proxy_configured):
        return Route.UI
    if isinstance(request, (ExtendVideoRequest, EditVideoRequest)):
        return Route.UI
    if _has_credit_cap(effective_max_credits, request.max_credits):
        return Route.UI
    # A mention can resolve to a reference after launch, which the direct frame cannot carry.
    if "@" in request.prompt:
        return Route.UI
    # A bare t2v plans direct (headless) unless an explicit duration or resolution rules out
    # every measured key: the transport reads the selection on the armed page and ends NotSent
    # when it is unread or unmeasured, so an unmeasured selection costs at most one extra
    # (headed) launch for the UI path.
    if is_bare_t2v(request):
        return Route.DIRECT if _bare_t2v_can_key(request) else Route.UI
    return Route.DIRECT if video_target(request) is not None else Route.UI


def _bare_t2v_can_key(request: GenerateVideoRequest) -> bool:
    """Some measured t2v key carries the request's aspect and any explicit duration and
    resolution (they win over the selection, so a key without them is never reached)."""
    return any(
        mode is Mode.T2V
        and aspect is request.aspect
        and request.duration in (None, duration)
        and request.resolution in (None, resolution)
        for (_, mode, duration, resolution, aspect) in MEASURED_VIDEO_KEYS
    )


def _catalog_value(row: object, name: str) -> object:
    if isinstance(row, dict):
        return cast("dict[str, object]", row).get(name)
    return getattr(row, name, None)


def _read_catalog_field(row: object, *names: str) -> str | None:
    for name in names:
        val = _catalog_value(row, name)
        if isinstance(val, str) and val:
            return val
    return None


def catalog_workflow_id(row: object) -> str | None:
    """The workflow id a catalog row records, under either key, or ``None``."""
    return _read_catalog_field(row, "workflow_id", "flow_workflow_id")


#: The ``source`` a video upscale lays over a catalog row Flow's listing did not confirm (the
#: read off, failed, or naming no routable record): the row may predate an extension (#1900).
UNCONFIRMED = "unconfirmed"
#: The ``source`` of a listed clip Flow's listing names but no route can send: not a video,
#: or an unmeasured aspect slot. Its current workflow is laid over a catalog row, so an older
#: catalogued workflow is never exported at any scale (#1900).
UNROUTABLE = "unroutable"
#: Row sources a 4K upscale (it spends credits) never sends direct.
_MENU_AT_4K = frozenset({"listing", UNCONFIRMED})


def direct_upscale_allowed(
    scale: str, *, flow_host: str, proxy_configured: bool, credit_capped: bool
) -> bool:
    """Whether the scale, host, proxy and credit cap allow a direct video upscale at all,
    whatever the clip."""
    return (
        scale in DIRECT_UPSCALE_SCALES
        and not (scale == "4k" and credit_capped)
        and _is_environment_supported(flow_host=flow_host, proxy_configured=proxy_configured)
    )


def choose_upscale_route(
    scale: str,
    catalog_row: object | None,
    *,
    flow_host: str,
    proxy_configured: bool,
    credit_capped: bool = False,
) -> Route:
    """Decide whether a video upscale request can be served directly over HTTP.

    A capped 4K goes to the menu, whose item carries the quote the cap is checked against. So
    does a 4K of a clip resolved from Flow's listing (``source: listing``): the check for an
    existing export keys on the unmeasured 4K id, and would miss a 4K the menu made. And so
    does a 4K of a catalog row the listing did not confirm (``source: unconfirmed``, #1900).
    A clip the listing names but cannot route (``source: unroutable``) goes to the menu at
    every scale.
    """
    allowed = direct_upscale_allowed(
        scale, flow_host=flow_host, proxy_configured=proxy_configured, credit_capped=credit_capped
    )
    direct = (
        allowed
        and catalog_workflow_id(catalog_row) is not None
        and upscale_aspect_slot(catalog_row) is not None
        and _catalog_value(catalog_row, "source") != UNROUTABLE
        and not (scale == "4k" and _catalog_value(catalog_row, "source") in _MENU_AT_4K)
    )
    return Route.DIRECT if direct else Route.UI


def choose_image_upscale_route(scale: str, *, flow_host: str, proxy_configured: bool) -> Route:
    """Decide whether an image upscale goes over direct HTTP; it needs no catalog row."""
    direct = scale in DIRECT_IMAGE_UPSCALE_SCALES and _is_environment_supported(
        flow_host=flow_host, proxy_configured=proxy_configured
    )
    return Route.DIRECT if direct else Route.UI


def upscale_aspect_slot(row: object) -> int | None:
    """The ``p0UkFb`` aspect slot for a catalogued clip, or ``None`` when unmeasured.

    Resolution is not catalogued: a source Flow will not upscale still surfaces as exit 22.
    """
    aspect = _read_catalog_field(row, "aspect", "aspect_ratio")
    return None if aspect is None else UPSCALE_ASPECT_SLOTS.get(aspect)


def plan_visibility(
    setting: VisibilitySetting | str,
    routes: Iterable[Route],
) -> BrowserVisibility:
    """Plan concrete browser visibility based on configuration and planned routes."""
    try:
        resolved_setting = VisibilitySetting(setting)
    except ValueError:
        resolved_setting = VisibilitySetting.AUTO

    if resolved_setting == VisibilitySetting.HEADLESS:
        return BrowserVisibility.HEADLESS
    if resolved_setting == VisibilitySetting.HEADED:
        return BrowserVisibility.HEADED

    if any(r == Route.UI for r in routes):
        return BrowserVisibility.HEADED
    return BrowserVisibility.HEADLESS
