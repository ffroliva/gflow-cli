"""Tests for generation route predicate and measured allowlists."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.api.generation_route import (
    IMAGE_WIRE_MODELS,
    MEASURED_VIDEO_KEYS,
    VIDEO_FAMILY_MODELS,
    Route,
    VideoWireTarget,
    choose_image_route,
    choose_image_upscale_route,
    choose_upscale_route,
    choose_video_route,
    direct_can_serve,
    plan_visibility,
    selected_video_request,
    upscale_aspect_slot,
    video_target,
)
from gflow_cli.api.image import (
    Aspect as ImageAspect,
)
from gflow_cli.api.image import (
    GenerateImageRequest,
    ImageRef,
)
from gflow_cli.api.image import (
    Model as ImageModel,
)
from gflow_cli.api.submit_policy import BrowserVisibility, VisibilitySetting
from gflow_cli.api.video import (
    Aspect as VideoAspect,
)
from gflow_cli.api.video import (
    GenerateVideoRequest,
    Mode,
    VideoModel,
)
from gflow_cli.config import UiMode, reset_settings


@dataclass
class FakeCatalogRow:
    flow_workflow_id: str | None = "wf-123"
    aspect_ratio: str | None = "16:9"
    model: str | None = "omni_1_2_flash"
    duration_seconds: float | None = 4.0
    workflow_id: str | None = None
    aspect: str | None = None

    def __post_init__(self) -> None:
        if self.workflow_id is None:
            self.workflow_id = self.flow_workflow_id
        if self.aspect is None:
            self.aspect = self.aspect_ratio


def test_route_never_reads_settings_or_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Route functions take environmental facts explicitly and never touch settings/proxies."""

    def _explode(*args: object, **kwargs: object) -> None:
        raise RuntimeError("Forbidden settings/proxy read in pure route domain module")

    _explode.cache_clear = lambda: None  # type: ignore[attr-defined]

    import urllib.request

    import gflow_cli.config

    monkeypatch.setattr(gflow_cli.config, "get_settings", _explode)
    monkeypatch.setattr(urllib.request, "getproxies", _explode)

    img_req = GenerateImageRequest(prompt="test", model=ImageModel.NARWHAL)
    vid_req = GenerateVideoRequest(
        prompt="test",
        mode=Mode.T2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution="360p",
        aspect=VideoAspect.LANDSCAPE,
    )
    row = FakeCatalogRow()

    assert choose_image_route(img_req, flow_host="", proxy_configured=False) == Route.DIRECT
    assert (
        choose_video_route(
            vid_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.DIRECT
    )
    assert choose_upscale_route("1080p", row, flow_host="", proxy_configured=False) == Route.DIRECT


def test_route_functions_have_no_environment_defaults() -> None:
    """Environmental parameters must be required keyword-only with no default."""
    import inspect

    expected_params: dict[object, set[str]] = {
        choose_image_route: {"flow_host", "proxy_configured"},
        choose_video_route: {"flow_host", "proxy_configured", "effective_max_credits"},
        choose_upscale_route: {"flow_host", "proxy_configured"},
    }

    for fn, params in expected_params.items():
        assert callable(fn)
        sig = inspect.signature(fn)
        for param_name in params:
            assert param_name in sig.parameters, f"{fn.__name__} missing parameter {param_name}"
            param = sig.parameters[param_name]
            assert param.kind == inspect.Parameter.KEYWORD_ONLY, (
                f"{fn.__name__}.{param_name} must be keyword-only"
            )
            assert param.default is inspect.Parameter.empty, (
                f"{fn.__name__}.{param_name} must not have a default (was {param.default!r})"
            )


def test_extend_and_edit_video_route_ui() -> None:
    """Extend and edit video requests route UI."""
    from gflow_cli.api.video import EditVideoRequest
    from gflow_cli.api.video_extend import ExtendVideoRequest

    extend_req = ExtendVideoRequest(
        media_id="00000000-0000-0000-0000-000000000001",
        project_id="00000000-0000-0000-0000-000000000002",
        scene_id="00000000-0000-0000-0000-000000000003",
        position=0,
        prompt="extend clip",
        model_key="veo_3_1_extension_lite",
        aspect="16:9",
    )
    assert (
        choose_video_route(
            extend_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )

    edit_req = EditVideoRequest(
        prompt="edit clip",
        source_media_id="00000000-0000-0000-0000-000000000001",
    )
    assert (
        choose_video_route(
            edit_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )


def test_unmeasured_shapes_route_ui() -> None:
    """r2v, extend, edit, end frame, ingredients, 4K upscale, Omni i2v at 9:16 route UI."""
    from gflow_cli.api.video import EditVideoRequest
    from gflow_cli.api.video_extend import ExtendVideoRequest

    # R2V
    r2v_req = GenerateVideoRequest(
        prompt="test r2v",
        mode=Mode.R2V,
        reference_images=(Path("ref.png"),),
    )
    assert (
        choose_video_route(
            r2v_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )

    # Extend
    extend_req = ExtendVideoRequest(
        media_id="00000000-0000-0000-0000-000000000001",
        project_id="00000000-0000-0000-0000-000000000002",
        scene_id="00000000-0000-0000-0000-000000000003",
        position=0,
        prompt="extend clip",
        model_key="veo_3_1_extension_lite",
        aspect="16:9",
    )
    assert (
        choose_video_route(
            extend_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )

    # Edit
    edit_req = EditVideoRequest(
        prompt="edit clip",
        source_media_id="00000000-0000-0000-0000-000000000001",
    )
    assert (
        choose_video_route(
            edit_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )

    # End frame on I2V
    end_frame_req = GenerateVideoRequest(
        prompt="test end frame",
        mode=Mode.I2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution="360p",
        aspect=VideoAspect.LANDSCAPE,
        start_image=Path("start.png"),
        end_image=Path("end.png"),
    )
    assert (
        choose_video_route(
            end_frame_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )

    # Ingredients (reference images on R2V)
    ingredients_req = GenerateVideoRequest(
        prompt="test ingredients",
        mode=Mode.R2V,
        reference_images=(Path("ingredient.png"),),
    )
    assert (
        choose_video_route(
            ingredients_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )

    # Character reference entities (on R2V)
    char_req = GenerateVideoRequest(
        prompt="test character",
        mode=Mode.R2V,
        reference_entities=("char-uuid",),
        reference_entity_names=("CharName",),
    )
    assert (
        choose_video_route(
            char_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )

    # 4K upscale
    assert (
        choose_upscale_route("4K", FakeCatalogRow(), flow_host="", proxy_configured=False)
        == Route.UI
    )

    # Omni I2V at 9:16 (unmeasured: only 16:9 is measured)
    omni_i2v_portrait = GenerateVideoRequest(
        prompt="test omni i2v portrait",
        mode=Mode.I2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution="360p",
        aspect=VideoAspect.PORTRAIT,
        start_image=Path("start.png"),
    )
    assert (
        choose_video_route(
            omni_i2v_portrait, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )


def test_credit_capped_video_routes_ui() -> None:
    """A credit cap on video routes UI because direct video has no wire quote."""
    # Cap on request
    req_capped = GenerateVideoRequest(
        prompt="test capped",
        mode=Mode.T2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution="360p",
        aspect=VideoAspect.LANDSCAPE,
        max_credits=10,
    )
    assert (
        choose_video_route(
            req_capped, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )

    # Cap passed as effective_max_credits
    req_uncapped = GenerateVideoRequest(
        prompt="test uncapped",
        mode=Mode.T2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution="360p",
        aspect=VideoAspect.LANDSCAPE,
    )
    assert (
        choose_video_route(
            req_uncapped, flow_host="", proxy_configured=False, effective_max_credits=10
        )
        == Route.UI
    )

    # No cap routes direct
    assert (
        choose_video_route(
            req_uncapped, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.DIRECT
    )


test_capped_video_routes_ui = test_credit_capped_video_routes_ui


def test_video_direct_only_for_exact_measured_tuple() -> None:
    """Exact measured tuples route DIRECT; unmeasured combinations route UI."""
    # 1. Omni 1.2 Flash T2V 4s 360p 16:9 -> DIRECT
    assert (
        choose_video_route(
            GenerateVideoRequest(
                prompt="p",
                mode=Mode.T2V,
                model=VideoModel.OMNI_1_2_FLASH,
                duration=4,
                resolution="360p",
                aspect=VideoAspect.LANDSCAPE,
            ),
            flow_host="",
            proxy_configured=False,
            effective_max_credits=None,
        )
        == Route.DIRECT
    )

    # 2. Omni 1.2 Flash T2V 4s 360p 9:16 -> DIRECT
    assert (
        choose_video_route(
            GenerateVideoRequest(
                prompt="p",
                mode=Mode.T2V,
                model=VideoModel.OMNI_1_2_FLASH,
                duration=4,
                resolution="360p",
                aspect=VideoAspect.PORTRAIT,
            ),
            flow_host="",
            proxy_configured=False,
            effective_max_credits=None,
        )
        == Route.DIRECT
    )

    # 5. Veo 3.1 Lite I2V None None 9:16 -> DIRECT
    assert (
        choose_video_route(
            GenerateVideoRequest(
                prompt="p",
                mode=Mode.I2V,
                model=VideoModel.VEO_3_1_LITE,
                duration=None,
                resolution=None,
                aspect=VideoAspect.PORTRAIT,
                start_image=Path("start.png"),
            ),
            flow_host="",
            proxy_configured=False,
            effective_max_credits=None,
        )
        == Route.DIRECT
    )

    # Unmeasured: Veo 3.1 Fast
    assert (
        choose_video_route(
            GenerateVideoRequest(
                prompt="p",
                mode=Mode.T2V,
                model=VideoModel.VEO_3_1_FAST,
                aspect=VideoAspect.LANDSCAPE,
            ),
            flow_host="",
            proxy_configured=False,
            effective_max_credits=None,
        )
        == Route.UI
    )

    # Unmeasured: Veo 3.1 Quality
    assert (
        choose_video_route(
            GenerateVideoRequest(
                prompt="p",
                mode=Mode.T2V,
                model=VideoModel.VEO_3_1_QUALITY,
                aspect=VideoAspect.LANDSCAPE,
            ),
            flow_host="",
            proxy_configured=False,
            effective_max_credits=None,
        )
        == Route.UI
    )

    # Unmeasured: Omni Flash (legacy)
    assert (
        choose_video_route(
            GenerateVideoRequest(
                prompt="p",
                mode=Mode.T2V,
                model=VideoModel.OMNI_FLASH,
                duration=4,
                resolution="360p",
                aspect=VideoAspect.LANDSCAPE,
            ),
            flow_host="",
            proxy_configured=False,
            effective_max_credits=None,
        )
        == Route.UI
    )

    # Unmeasured: duration 6s for Omni 1.2 Flash
    assert (
        choose_video_route(
            GenerateVideoRequest(
                prompt="p",
                mode=Mode.T2V,
                model=VideoModel.OMNI_1_2_FLASH,
                duration=6,
                resolution="360p",
                aspect=VideoAspect.LANDSCAPE,
            ),
            flow_host="",
            proxy_configured=False,
            effective_max_credits=None,
        )
        == Route.UI
    )

    # Unmeasured: resolution 720p for Omni 1.2 Flash
    assert (
        choose_video_route(
            GenerateVideoRequest(
                prompt="p",
                mode=Mode.T2V,
                model=VideoModel.OMNI_1_2_FLASH,
                duration=4,
                resolution="720p",
                aspect=VideoAspect.LANDSCAPE,
            ),
            flow_host="",
            proxy_configured=False,
            effective_max_credits=None,
        )
        == Route.UI
    )

    # Count > 1 routes UI
    assert (
        choose_video_route(
            GenerateVideoRequest(
                prompt="p",
                mode=Mode.T2V,
                model=VideoModel.OMNI_1_2_FLASH,
                duration=4,
                resolution="360p",
                aspect=VideoAspect.LANDSCAPE,
                count=2,
            ),
            flow_host="",
            proxy_configured=False,
            effective_max_credits=None,
        )
        == Route.UI
    )


def test_i2v_model_none_normalises_to_veo_3_1_i2v_lite_and_routes_direct() -> None:
    """I2V with model=None normalises to VEO_3_1_LITE and routes DIRECT; a bare T2V routes
    DIRECT too (Task 29): its key is the account's selection, read on the armed page."""
    # I2V with model=None at 9:16
    i2v_req = GenerateVideoRequest(
        prompt="p",
        mode=Mode.I2V,
        model=None,
        aspect=VideoAspect.PORTRAIT,
        start_image=Path("start.png"),
    )
    assert (
        choose_video_route(
            i2v_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.DIRECT
    )

    # T2V with model=None routes DIRECT: the transport keys it from the account's selection
    t2v_req = GenerateVideoRequest(
        prompt="p",
        mode=Mode.T2V,
        model=None,
        aspect=VideoAspect.LANDSCAPE,
    )
    assert (
        choose_video_route(
            t2v_req, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.DIRECT
    )


def test_omni_with_unset_duration_or_resolution_routes_ui() -> None:
    """Omni tuple with duration or resolution left None routes UI (unlisted in table)."""
    # Unset duration
    req_no_dur = GenerateVideoRequest(
        prompt="p",
        mode=Mode.T2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=None,
        resolution="360p",
        aspect=VideoAspect.LANDSCAPE,
    )
    assert (
        choose_video_route(
            req_no_dur, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )

    # Unset resolution
    req_no_res = GenerateVideoRequest(
        prompt="p",
        mode=Mode.T2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution=None,
        aspect=VideoAspect.LANDSCAPE,
    )
    assert (
        choose_video_route(
            req_no_res, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )

    # Unset both
    req_neither = GenerateVideoRequest(
        prompt="p",
        mode=Mode.T2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=None,
        resolution=None,
        aspect=VideoAspect.LANDSCAPE,
    )
    assert (
        choose_video_route(
            req_neither, flow_host="", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )


def test_proxy_routes_ui() -> None:
    """A configured browser proxy forces image and video routes to UI."""
    img_req = GenerateImageRequest(prompt="test", model=ImageModel.NARWHAL)
    vid_req = GenerateVideoRequest(
        prompt="test",
        mode=Mode.T2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution="360p",
        aspect=VideoAspect.LANDSCAPE,
    )
    assert choose_image_route(img_req, flow_host="", proxy_configured=True) == Route.UI
    assert (
        choose_video_route(vid_req, flow_host="", proxy_configured=True, effective_max_credits=None)
        == Route.UI
    )


def test_labs_host_routes_ui() -> None:
    """Flow host labs.google forces image and video routes to UI."""
    img_req = GenerateImageRequest(prompt="test", model=ImageModel.NARWHAL)
    vid_req = GenerateVideoRequest(
        prompt="test",
        mode=Mode.T2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution="360p",
        aspect=VideoAspect.LANDSCAPE,
    )
    assert choose_image_route(img_req, flow_host="labs.google", proxy_configured=False) == Route.UI
    assert (
        choose_video_route(
            vid_req, flow_host="labs.google", proxy_configured=False, effective_max_credits=None
        )
        == Route.UI
    )


def _upscale(scale: str, row: object | None) -> Route:
    return choose_upscale_route(scale, row, flow_host="", proxy_configured=False)


def test_upscale_route_needs_a_catalogued_workflow_and_aspect() -> None:
    """No catalog row, no workflow id, or no aspect: the download menu."""
    assert _upscale("1080p", None) is Route.UI
    assert _upscale("1080p", FakeCatalogRow(workflow_id=None, flow_workflow_id=None)) is Route.UI
    assert _upscale("1080p", FakeCatalogRow(aspect=None, aspect_ratio=None)) is Route.UI


@pytest.mark.parametrize("scale", ["1080p", "720p", "270p"])
@pytest.mark.parametrize("aspect", ["16:9", "landscape", "9:16", "portrait"])
def test_upscale_route_direct_for_every_measured_scale(scale: str, aspect: str) -> None:
    """Spike 2026-12-07: 1080p, 720p and 270p go direct whatever the model or duration."""
    for row in (
        FakeCatalogRow(aspect_ratio=aspect),
        FakeCatalogRow(aspect_ratio=aspect, model="veo_3_1_lite", duration_seconds=None),
        FakeCatalogRow(aspect_ratio=aspect, model=None, duration_seconds=8.0),
    ):
        assert _upscale(scale, row) is Route.DIRECT


def test_upscale_route_4k_direct_by_decision_unless_capped() -> None:
    """4K goes direct by decision (unmeasured); a credit cap needs the menu's quote."""
    assert _upscale("4k", FakeCatalogRow()) is Route.DIRECT
    capped = choose_upscale_route(
        "4k", FakeCatalogRow(), flow_host="", proxy_configured=False, credit_capped=True
    )
    assert capped is Route.UI
    # A cap is irrelevant to the free scales.
    free = choose_upscale_route(
        "1080p", FakeCatalogRow(), flow_host="", proxy_configured=False, credit_capped=True
    )
    assert free is Route.DIRECT


def test_upscale_route_4k_of_a_listing_resolved_clip_stays_on_the_menu() -> None:
    """The existing-export check keys on the unmeasured 4K id: a 4K the menu made would be
    missed and bought again, so a clip the catalog lacks keeps the menu at 4K only."""
    listed = {"workflow_id": "wf", "aspect": "16:9", "source": "listing"}
    assert _upscale("4k", listed) is Route.UI
    assert _upscale("1080p", listed) is Route.DIRECT
    assert _upscale("4k", {"workflow_id": "wf", "aspect": "16:9"}) is Route.DIRECT


def test_upscale_route_4k_of_an_unconfirmed_catalog_row_stays_on_the_menu() -> None:
    """A catalog row the listing did not confirm may predate an extension (#1900): 4K, which
    spends credits, keeps the menu; the 0-credit scales still go direct."""
    unconfirmed = {"workflow_id": "wf", "aspect": "16:9", "source": "unconfirmed"}
    assert _upscale("4k", unconfirmed) is Route.UI
    assert _upscale("270p", unconfirmed) is Route.DIRECT


def test_upscale_route_ui_for_unmeasured_aspects() -> None:
    """A square or unknown aspect was never measured."""
    assert _upscale("1080p", FakeCatalogRow(aspect_ratio="1:1")) is Route.UI
    assert _upscale("1080p", FakeCatalogRow(aspect_ratio="square")) is Route.UI


def test_upscale_aspect_slot() -> None:
    assert upscale_aspect_slot(FakeCatalogRow(aspect_ratio="16:9")) == 2
    assert upscale_aspect_slot(FakeCatalogRow(aspect_ratio="portrait")) == 1
    assert upscale_aspect_slot(FakeCatalogRow(aspect_ratio="1:1")) is None
    assert upscale_aspect_slot({"aspect_ratio": "9:16"}) == 1


def test_plan_visibility_headed_when_any_route_is_ui() -> None:
    """plan_visibility selects HEADED if any route is UI under AUTO; otherwise HEADLESS."""
    # AUTO with mixed or UI routes -> HEADED
    assert (
        plan_visibility(VisibilitySetting.AUTO, [Route.DIRECT, Route.UI])
        == BrowserVisibility.HEADED
    )
    assert (
        plan_visibility(VisibilitySetting.AUTO, [Route.UI, Route.DIRECT])
        == BrowserVisibility.HEADED
    )
    assert plan_visibility(VisibilitySetting.AUTO, [Route.UI]) == BrowserVisibility.HEADED

    # AUTO with all DIRECT routes -> HEADLESS
    assert plan_visibility(VisibilitySetting.AUTO, [Route.DIRECT]) == BrowserVisibility.HEADLESS
    assert (
        plan_visibility(VisibilitySetting.AUTO, [Route.DIRECT, Route.DIRECT])
        == BrowserVisibility.HEADLESS
    )
    assert plan_visibility(VisibilitySetting.AUTO, []) == BrowserVisibility.HEADLESS

    # HEADED pins HEADED regardless of routes
    assert plan_visibility(VisibilitySetting.HEADED, [Route.DIRECT]) == BrowserVisibility.HEADED
    assert plan_visibility(VisibilitySetting.HEADED, [Route.UI]) == BrowserVisibility.HEADED
    assert plan_visibility(VisibilitySetting.HEADED, []) == BrowserVisibility.HEADED


def test_auto_ui_route_launches_headed() -> None:
    """Every UI-bound shape launches HEADED under AUTO."""
    # R2V
    r2v_req = GenerateVideoRequest(prompt="p", mode=Mode.R2V, reference_images=(Path("r.png"),))
    assert (
        plan_visibility(
            VisibilitySetting.AUTO,
            [
                choose_video_route(
                    r2v_req, flow_host="", proxy_configured=False, effective_max_credits=None
                )
            ],
        )
        == BrowserVisibility.HEADED
    )

    # End-frame I2V
    end_frame_req = GenerateVideoRequest(
        prompt="p",
        mode=Mode.I2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution="360p",
        aspect=VideoAspect.LANDSCAPE,
        start_image=Path("s.png"),
        end_image=Path("end.png"),
    )
    assert (
        plan_visibility(
            VisibilitySetting.AUTO,
            [
                choose_video_route(
                    end_frame_req,
                    flow_host="",
                    proxy_configured=False,
                    effective_max_credits=None,
                )
            ],
        )
        == BrowserVisibility.HEADED
    )

    # An upscale the route cannot send direct (a square clip)
    square = FakeCatalogRow(aspect_ratio="1:1")
    for scale in ("4k", "720p", "270p"):
        route = choose_upscale_route(scale, square, flow_host="", proxy_configured=False)
        assert plan_visibility(VisibilitySetting.AUTO, [route]) == BrowserVisibility.HEADED

    # Local --ref I2I, not uploaded yet
    local_ref_req = GenerateImageRequest(
        prompt="p",
        model=ImageModel.NARWHAL,
        ref_paths=[Path("local.png")],
    )
    assert (
        plan_visibility(
            VisibilitySetting.AUTO,
            [choose_image_route(local_ref_req, flow_host="", proxy_configured=False)],
        )
        == BrowserVisibility.HEADED
    )

    # Capped video
    capped_vid = GenerateVideoRequest(
        prompt="p",
        mode=Mode.T2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution="360p",
        aspect=VideoAspect.LANDSCAPE,
        max_credits=5,
    )
    assert (
        plan_visibility(
            VisibilitySetting.AUTO,
            [
                choose_video_route(
                    capped_vid, flow_host="", proxy_configured=False, effective_max_credits=None
                )
            ],
        )
        == BrowserVisibility.HEADED
    )


def test_explicit_headless_keeps_ui_shapes_headless() -> None:
    """Explicit HEADLESS setting stays HEADLESS even for UI routes."""
    assert plan_visibility(VisibilitySetting.HEADLESS, [Route.UI]) == BrowserVisibility.HEADLESS
    assert plan_visibility(VisibilitySetting.HEADLESS, [Route.DIRECT]) == BrowserVisibility.HEADLESS
    assert plan_visibility("headless", [Route.UI]) == BrowserVisibility.HEADLESS

    # Unmeasured UI shape under explicit headless
    r2v_req = GenerateVideoRequest(prompt="p", mode=Mode.R2V, reference_images=(Path("r.png"),))
    assert (
        plan_visibility(
            VisibilitySetting.HEADLESS,
            [
                choose_video_route(
                    r2v_req, flow_host="", proxy_configured=False, effective_max_credits=None
                )
            ],
        )
        == BrowserVisibility.HEADLESS
    )


def test_measured_video_keys_aspect_is_strictly_video_aspect() -> None:
    """Allowlist keys are keyed on VideoAspect only; string aspect aliases are rejected."""
    for key in MEASURED_VIDEO_KEYS:
        aspect = key[4]
        assert isinstance(aspect, VideoAspect)
        assert type(aspect) is VideoAspect


def test_measured_keys_exist_in_htrjv_fixture() -> None:
    """Every wire key in MEASURED_VIDEO_KEYS and IMAGE_WIRE_MODELS exists in HTrJv fixture."""
    fixture_path = (
        Path(__file__).resolve().parents[1] / "fixtures" / "flow_htrjv_model_families.json"
    )
    assert fixture_path.exists(), f"Fixture missing: {fixture_path}"

    fixture_data = json.loads(fixture_path.read_text(encoding="utf-8"))
    fixture_keys: set[str] = set()
    for family in fixture_data.get("families", []):
        if len(family) > 1 and isinstance(family[1], list):
            for entry in family[1]:
                if entry and isinstance(entry, list) and isinstance(entry[0], str):
                    fixture_keys.add(entry[0])

    # Check video wire keys
    assert MEASURED_VIDEO_KEYS, "MEASURED_VIDEO_KEYS must not be empty"
    for target in MEASURED_VIDEO_KEYS.values():
        wire_key = target.wire_key if isinstance(target, VideoWireTarget) else target[0]
        assert wire_key in fixture_keys, f"Video wire key {wire_key!r} not in HTrJv fixture"

    # Check image wire models
    assert IMAGE_WIRE_MODELS, "IMAGE_WIRE_MODELS must not be empty"
    for img_model_name in IMAGE_WIRE_MODELS.values():
        assert img_model_name in fixture_keys, (
            f"Image wire model {img_model_name!r} not in HTrJv fixture"
        )


def test_gem_pix_2_route_mirrors_harbor_seal() -> None:
    """GEM_PIX_2 routes DIRECT only for 9:16 n1 with at most one reference (#1906); 16:9,
    n2, or two references route UI."""
    # 9:16 (portrait) n1 -> direct
    req_direct = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.GEM_PIX_2,
        aspect=ImageAspect.PORTRAIT,
        count=1,
    )
    assert choose_image_route(req_direct, flow_host="", proxy_configured=False) == Route.DIRECT

    # 16:9 (landscape) -> UI
    req_land = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.GEM_PIX_2,
        aspect=ImageAspect.LANDSCAPE,
        count=1,
    )
    assert choose_image_route(req_land, flow_host="", proxy_configured=False) == Route.UI

    # n2 -> UI
    req_n2 = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.GEM_PIX_2,
        aspect=ImageAspect.PORTRAIT,
        count=2,
    )
    assert choose_image_route(req_n2, flow_host="", proxy_configured=False) == Route.UI

    # one reference from another project -> direct (#1906, measured)
    req_ref = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.GEM_PIX_2,
        aspect=ImageAspect.PORTRAIT,
        count=1,
        refs=[ImageRef("uuid-1")],
    )
    assert choose_image_route(req_ref, flow_host="", proxy_configured=False) == Route.DIRECT
    # an in-project reference -> UI (measured from another project only)
    req_in = replace(req_ref, refs=[ImageRef("uuid-1", in_project=True, display_name="img1")])
    assert choose_image_route(req_in, flow_host="", proxy_configured=False) == Route.UI

    # two references -> UI (measured with nano2 only)
    req_refs = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.GEM_PIX_2,
        aspect=ImageAspect.PORTRAIT,
        count=1,
        refs=[ImageRef("uuid-1"), ImageRef("uuid-2")],
    )
    assert choose_image_route(req_refs, flow_host="", proxy_configured=False) == Route.UI

    # one reference, landscape -> UI
    req_ref_land = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.GEM_PIX_2,
        aspect=ImageAspect.LANDSCAPE,
        count=1,
        refs=[ImageRef("uuid-1")],
    )
    assert choose_image_route(req_ref_land, flow_host="", proxy_configured=False) == Route.UI


def test_direct_can_serve_rules() -> None:
    """direct_can_serve preserves #1549 and #1552 allowlist rules."""
    # Beluga (Narwhal)
    req_beluga = GenerateImageRequest(prompt="a cat", model=ImageModel.NARWHAL)
    assert direct_can_serve(req_beluga) is True

    # Beluga with in-project ref (no local_path, display_name present)
    req_beluga_ref = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.NARWHAL,
        refs=[ImageRef("uuid-1", in_project=True, display_name="img1")],
    )
    assert direct_can_serve(req_beluga_ref) is True

    # Harbor Seal (nano2-lite): portrait count 1, 0 or 1 ref -> True; landscape or count 2 -> False
    req_lite = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.HARBOR_SEAL,
        aspect=ImageAspect.PORTRAIT,
        count=1,
    )
    assert direct_can_serve(req_lite) is True
    assert direct_can_serve(replace(req_lite, aspect=ImageAspect.LANDSCAPE)) is False
    assert direct_can_serve(replace(req_lite, count=2)) is False
    req_lite_ref = replace(req_lite, refs=[ImageRef("uuid-1")])
    assert direct_can_serve(req_lite_ref) is True
    in_project = [ImageRef("uuid-1", in_project=True, display_name="img1")]
    assert direct_can_serve(replace(req_lite_ref, refs=in_project)) is True  # #2332
    # nano-pro is unmeasured: a captioned image of this project keeps the composer.
    pro = replace(req_lite_ref, refs=in_project, model=ImageModel.GEM_PIX_2)
    assert direct_can_serve(pro) is False
    assert direct_can_serve(replace(req_lite_ref, count=2)) is False

    # Nano3: all five classic aspects for text-to-image; the legacy one-ref form stays 9:16.
    req_nb3 = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.BELUGA_THINKING_MED,
        aspect=ImageAspect.LANDSCAPE,
        count=1,
    )
    assert direct_can_serve(req_nb3) is True
    assert direct_can_serve(replace(req_nb3, aspect=ImageAspect.LANDSCAPE_THREE_TWO)) is False
    assert direct_can_serve(replace(req_nb3, count=2)) is False
    req_nb3_ref = replace(req_nb3, aspect=ImageAspect.PORTRAIT, refs=[ImageRef("uuid-1")])
    assert direct_can_serve(req_nb3_ref) is True
    assert direct_can_serve(replace(req_nb3_ref, refs=in_project)) is True
    assert direct_can_serve(replace(req_nb3_ref, count=2)) is False

    # Agentic UI mode -> False
    req_agentic = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.NARWHAL,
        ui_mode=UiMode.AGENTIC,
    )
    assert direct_can_serve(req_agentic) is False

    # Raw @ in prompt -> False
    req_at = GenerateImageRequest(
        prompt="a cat @character",
        model=ImageModel.NARWHAL,
    )
    assert direct_can_serve(req_at) is False


@pytest.mark.parametrize(
    "aspect",
    [
        ImageAspect.PORTRAIT,
        ImageAspect.LANDSCAPE,
        ImageAspect.SQUARE,
        ImageAspect.LANDSCAPE_FOUR_THREE,
        ImageAspect.PORTRAIT_THREE_FOUR,
    ],
)
def test_measured_five_aspects_route_direct_with_nano2(aspect: ImageAspect) -> None:
    req = GenerateImageRequest(prompt="a cat", model=ImageModel.NARWHAL, aspect=aspect)
    assert direct_can_serve(req) is True
    assert choose_image_route(req, flow_host="", proxy_configured=False) is Route.DIRECT


@pytest.mark.parametrize(
    "aspect",
    [
        ImageAspect.LANDSCAPE_EIGHT_ONE,
        ImageAspect.LANDSCAPE_FOUR_ONE,
        ImageAspect.LANDSCAPE_TWENTY_ONE_NINE,
        ImageAspect.LANDSCAPE_THREE_TWO,
        ImageAspect.LANDSCAPE_FIVE_FOUR,
        ImageAspect.PORTRAIT_ONE_EIGHT,
        ImageAspect.PORTRAIT_ONE_FOUR,
        ImageAspect.PORTRAIT_TWO_THREE,
        ImageAspect.PORTRAIT_FOUR_FIVE,
    ],
)
def test_additional_nine_aspects_always_route_ui(aspect: ImageAspect) -> None:
    """#1967: unmeasured direct wire codes must never route direct."""
    req = GenerateImageRequest(prompt="a cat", model=ImageModel.NARWHAL, aspect=aspect)
    assert direct_can_serve(req) is False
    assert choose_image_route(req, flow_host="", proxy_configured=False) is Route.UI


@pytest.mark.parametrize(
    "ref",
    [
        # Catalogued in another project: Flow references it by media id (#933, measured).
        ImageRef("uuid-1", display_name="img1"),
        # ...with its catalogued local file and no caption: the file is not uploaded.
        ImageRef("uuid-1", local_path="a.jpg", local_sha256="0" * 64),
        # Not catalogued at all.
        ImageRef("uuid-1"),
    ],
)
def test_a_uuid_ref_from_outside_the_project_goes_direct(ref: ImageRef) -> None:
    request = GenerateImageRequest(prompt="a cat", model=ImageModel.NARWHAL, refs=[ref])
    assert direct_can_serve(request) is True


def test_an_uncaptioned_in_project_ref_goes_direct() -> None:
    """The stand-in chip caption "image" was measured in-project (#1906)."""
    ref = ImageRef("uuid-1", in_project=True)
    request = GenerateImageRequest(prompt="a cat", model=ImageModel.NARWHAL, refs=[ref])
    assert direct_can_serve(request) is True


@pytest.mark.parametrize(
    "model", [ImageModel.HARBOR_SEAL, ImageModel.BELUGA_THINKING_MED, ImageModel.GEM_PIX_2]
)
def test_an_uncaptioned_in_project_ref_goes_direct_on_every_model(model: ImageModel) -> None:
    """Measured with nano2-lite and nano3 (#2111); the composer refuses that ref anyway."""
    request = GenerateImageRequest(
        prompt="a cat",
        model=model,
        aspect=ImageAspect.PORTRAIT,
        refs=[ImageRef("uuid-1", in_project=True)],
    )
    assert direct_can_serve(request) is True


def test_an_uncaptioned_in_project_ref_with_its_local_file_goes_direct() -> None:
    """The usual catalogued case: the downloaded file is kept, the caption is not. The UI
    refuses an uncaptioned ref, so the media id goes direct (#1906)."""
    ref = ImageRef("uuid-1", in_project=True, local_path="a", local_sha256="0" * 64)
    request = GenerateImageRequest(prompt="a cat", model=ImageModel.NARWHAL, refs=[ref])
    assert direct_can_serve(request) is True


def test_a_run_batch_child_of_an_uncaptioned_parent_goes_direct_only() -> None:
    """A `gflow run` "batch:N" row references its parent in place with no file; a parent
    Flow returned without a caption gets the stand-in, so it goes direct, and direct is its
    only route (#1906, #2111)."""
    from gflow_cli.api.transports.direct_http._route import direct_only

    child = ImageRef("uuid-parent", display_name="", in_project=True)
    request = GenerateImageRequest(prompt="a cat", model=ImageModel.NARWHAL, refs=[child])
    assert direct_can_serve(request) is True
    assert direct_only(request) is True
    lite = replace(request, model=ImageModel.HARBOR_SEAL)
    assert direct_only(lite) is True
    # Outside the measured single shape the child still has no route.
    assert direct_can_serve(replace(lite, count=2)) is False


def test_an_in_project_ref_with_its_local_file_goes_direct() -> None:
    """Flow takes the media id wherever the image is; the composer's picker finds only the
    images outside every collection (#2332)."""
    ref = ImageRef(
        "uuid-1", in_project=True, display_name="i", local_path="a", local_sha256="0" * 64
    )
    request = GenerateImageRequest(prompt="a cat", model=ImageModel.NARWHAL, refs=[ref])
    assert direct_can_serve(request) is True


@pytest.mark.parametrize(
    "refs",
    [
        [ImageRef("uuid-1", display_name="a"), ImageRef("uuid-2", display_name="b")],
        [
            ImageRef("uuid-1", in_project=True, display_name="a"),
            ImageRef("uuid-2", in_project=True, display_name="b"),
        ],
        [ImageRef(f"uuid-{i}", in_project=i % 2 == 0, display_name=f"c{i}") for i in range(4)],
    ],
)
def test_several_refs_go_direct_with_nano2_and_count_1(refs: list[ImageRef]) -> None:
    """Measured with 2 and 4 references, from this project, another one and both (#1906)."""
    request = GenerateImageRequest(prompt="a cat", model=ImageModel.NARWHAL, refs=refs)
    assert direct_can_serve(request) is True


def _nano3_refs(total: int, **changes: Any) -> GenerateImageRequest:
    request = GenerateImageRequest(
        prompt="a cat",
        model=ImageModel.BELUGA_THINKING_MED,
        aspect=ImageAspect.PORTRAIT_THREE_FOUR,
        refs=[ImageRef(f"u{i}", in_project=True, display_name=f"c{i}") for i in range(total)],
    )
    return replace(request, **changes)


_CLASSIC_IMAGE_ASPECTS = (
    ImageAspect.PORTRAIT,
    ImageAspect.LANDSCAPE,
    ImageAspect.SQUARE,
    ImageAspect.LANDSCAPE_FOUR_THREE,
    ImageAspect.PORTRAIT_THREE_FOUR,
)


@pytest.mark.parametrize("aspect", _CLASSIC_IMAGE_ASPECTS)
def test_nano3_text_to_image_classic_aspects_go_direct(aspect: ImageAspect) -> None:
    assert direct_can_serve(_nano3_refs(0, aspect=aspect)) is True


@pytest.mark.parametrize("aspect", _CLASSIC_IMAGE_ASPECTS)
def test_nano3_one_captioned_in_project_ref_goes_direct_at_classic_aspects(
    aspect: ImageAspect,
) -> None:
    assert direct_can_serve(_nano3_refs(1, aspect=aspect)) is True


@pytest.mark.parametrize(
    ("aspect", "in_project", "display_name"),
    [
        (ImageAspect.PORTRAIT, False, None),
        (ImageAspect.PORTRAIT, True, None),
        (ImageAspect.LANDSCAPE, False, "caption"),
        (ImageAspect.LANDSCAPE, True, None),
        (ImageAspect.LANDSCAPE, True, "  \t "),
    ],
)
def test_nano3_one_ref_other_than_captioned_in_project_is_portrait_only(
    aspect: ImageAspect, in_project: bool, display_name: str | None
) -> None:
    request = _nano3_refs(
        1,
        aspect=aspect,
        refs=(ImageRef("one", in_project=in_project, display_name=display_name),),
    )
    assert direct_can_serve(request) is (aspect is ImageAspect.PORTRAIT)


@pytest.mark.parametrize("aspect", _CLASSIC_IMAGE_ASPECTS)
def test_nano3_two_captioned_in_project_refs_go_direct_at_classic_aspects(
    aspect: ImageAspect,
) -> None:
    assert direct_can_serve(_nano3_refs(2, aspect=aspect)) is True


@pytest.mark.parametrize(
    "aspect",
    _CLASSIC_IMAGE_ASPECTS[:-1],
)
@pytest.mark.parametrize("ref_count", [2, 3, 4, 5])
def test_nano3_multiple_refs_other_aspects_require_two_captioned_in_project_refs(
    aspect: ImageAspect, ref_count: int
) -> None:
    refs = tuple(
        ImageRef(f"u{i}", in_project=i < 2, display_name=f"c{i}") for i in range(ref_count)
    )
    request = _nano3_refs(ref_count, aspect=aspect, refs=refs)
    assert direct_can_serve(request) is (ref_count == 2)


@pytest.mark.parametrize("ref_count", [2, 3, 4, 5])
def test_nano3_three_to_five_refs_keep_existing_three_four_shape(
    ref_count: int,
) -> None:
    refs = tuple(
        ImageRef(f"u{i}", in_project=i % 2 == 0, display_name=f"c{i}") for i in range(ref_count)
    )
    assert direct_can_serve(_nano3_refs(ref_count, refs=refs)) is True


@pytest.mark.parametrize(
    "refs",
    [
        (
            ImageRef("same", in_project=True, display_name="first"),
            ImageRef("SAME", in_project=True, display_name="second"),
        ),
        (
            ImageRef("one", in_project=True, display_name="caption"),
            ImageRef("two", in_project=True, display_name=" \t "),
        ),
    ],
)
def test_nano3_two_refs_reject_duplicate_or_blank_caption_outside_three_four(
    refs: tuple[ImageRef, ...],
) -> None:
    assert direct_can_serve(_nano3_refs(2, aspect=ImageAspect.SQUARE, refs=refs)) is False


@pytest.mark.parametrize(
    "aspect",
    _CLASSIC_IMAGE_ASPECTS[:-1],
)
def test_nano3_three_to_five_refs_stay_at_three_four(aspect: ImageAspect) -> None:
    assert direct_can_serve(_nano3_refs(3, aspect=aspect)) is False


@pytest.mark.parametrize(
    "request_",
    [
        _nano3_refs(6),
        _nano3_refs(0, count=2),
        _nano3_refs(1, count=2),
        _nano3_refs(2, count=2),
        _nano3_refs(0, aspect=ImageAspect.LANDSCAPE_THREE_TWO),
        _nano3_refs(2, aspect=ImageAspect.LANDSCAPE_THREE_TWO),
        _nano3_refs(2, reference_entities=("e1",), reference_entity_names=("Mia",)),
        _nano3_refs(0, reference_entities=("e1",), reference_entity_names=("Mia",)),
        _nano3_refs(2, resolution="2k"),
        _nano3_refs(0, resolution="2k"),
        _nano3_refs(5, model=ImageModel.NARWHAL),
        _nano3_refs(2, model=ImageModel.NARWHAL),
        _nano3_refs(2, model=ImageModel.GEM_PIX_2),
    ],
)
def test_other_nano3_ref_shapes_stay_ui(request_: GenerateImageRequest) -> None:
    assert direct_can_serve(request_) is False


@pytest.mark.parametrize(
    "request_",
    [
        # more references than were measured
        GenerateImageRequest(
            prompt="a cat",
            model=ImageModel.NARWHAL,
            refs=[ImageRef(f"uuid-{i}") for i in range(5)],
        ),
        # several references with count 2: unmeasured
        GenerateImageRequest(
            prompt="a cat",
            model=ImageModel.NARWHAL,
            count=2,
            refs=[ImageRef("uuid-1"), ImageRef("uuid-2")],
        ),
        # one in-project ref holding its local file: the upload rules
        GenerateImageRequest(
            prompt="a cat",
            model=ImageModel.NARWHAL,
            refs=[
                ImageRef("uuid-1"),
                ImageRef(
                    "uuid-2",
                    in_project=True,
                    display_name="b",
                    local_path="a",
                    local_sha256="0" * 64,
                ),
            ],
        ),
        # several references at another aspect: measured portrait only
        GenerateImageRequest(
            prompt="a cat",
            model=ImageModel.NARWHAL,
            aspect=ImageAspect.LANDSCAPE,
            refs=[ImageRef("uuid-1"), ImageRef("uuid-2")],
        ),
        # the same reference twice
        GenerateImageRequest(
            prompt="a cat",
            model=ImageModel.NARWHAL,
            refs=[ImageRef("uuid-1"), ImageRef("uuid-1")],
        ),
        # several references with one that would get the stand-in caption: measured alone only
        GenerateImageRequest(
            prompt="a cat",
            model=ImageModel.NARWHAL,
            refs=[ImageRef("uuid-1", display_name="a"), ImageRef("uuid-2", in_project=True)],
        ),
        GenerateImageRequest(
            prompt="a cat",
            model=ImageModel.NARWHAL,
            refs=[ImageRef("uuid-1", display_name="a"), ImageRef("uuid-2")],
        ),
        # ...whatever its letter case
        GenerateImageRequest(
            prompt="a cat",
            model=ImageModel.NARWHAL,
            refs=[ImageRef("UUID-1"), ImageRef("uuid-1")],
        ),
        # several references with nano2-lite: measured with nano2 only
        GenerateImageRequest(
            prompt="a cat",
            model=ImageModel.HARBOR_SEAL,
            refs=[ImageRef("uuid-1"), ImageRef("uuid-2")],
        ),
    ],
)
def test_unmeasured_multi_ref_shapes_stay_ui(request_: GenerateImageRequest) -> None:
    assert direct_can_serve(request_) is False


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"model": ImageModel.HARBOR_SEAL}, "with nano2-lite (nano2 or nano3 only)"),
        (
            {"model": ImageModel.BELUGA_THINKING_MED, "aspect": ImageAspect.LANDSCAPE_THREE_TWO},
            "at 3:2 (3:4 only)",
        ),
        (
            {"model": ImageModel.BELUGA_THINKING_MED, "aspect": ImageAspect.LANDSCAPE},
            "not both in this project",
        ),
        ({"count": 2}, "count"),
        ({"aspect": ImageAspect.LANDSCAPE}, "at 16:9 (9:16 only)"),
        ({"refs": [ImageRef(f"u{i}", display_name="c") for i in range(5)]}, "more than 4"),
        ({"refs": [ImageRef("u1", display_name="c"), ImageRef("U1", display_name="c")]}, "twice"),
        ({"refs": [ImageRef("u1", display_name="c"), ImageRef("u2")]}, "uncaptioned"),
        ({"refs": [ImageRef("u1", display_name="c")]}, None),
        ({}, None),
    ],
)
def test_multi_ref_limit_names_the_broken_limit(
    changes: dict[str, Any], reason: str | None
) -> None:
    from gflow_cli.api.generation_route import multi_ref_limit

    two = [ImageRef("u1", display_name="a"), ImageRef("u2", display_name="b")]
    request = replace(GenerateImageRequest(prompt="a cat", refs=two), **changes)
    limit = multi_ref_limit(request)
    assert (limit is None) if reason is None else (reason in (limit or ""))


def test_nano3_two_refs_at_other_aspects_name_project_and_caption_requirements() -> None:
    from gflow_cli.api.generation_route import multi_ref_limit

    foreign = _nano3_refs(
        2,
        aspect=ImageAspect.SQUARE,
        refs=(
            ImageRef("one", in_project=False, display_name="a"),
            ImageRef("two", in_project=False, display_name="b"),
        ),
    )
    blank = replace(
        foreign,
        refs=(
            ImageRef("one", in_project=True, display_name="a"),
            ImageRef("two", in_project=True, display_name="  "),
        ),
    )
    assert multi_ref_limit(foreign) == "two image references that are not both in this project"
    assert multi_ref_limit(blank) == "two image references with a blank caption"


@pytest.mark.parametrize(
    "request_",
    [
        # only the hand-built frame was ever sent for these; the app's frame was not captured
        GenerateVideoRequest(
            prompt="p",
            mode=Mode.I2V,
            model=VideoModel.OMNI_1_2_FLASH,
            duration=4,
            resolution="360p",
            aspect=VideoAspect.LANDSCAPE,
            start_image=Path("start.png"),
        ),
        GenerateVideoRequest(
            prompt="p", mode=Mode.T2V, model=VideoModel.VEO_3_1_LITE, aspect=VideoAspect.LANDSCAPE
        ),
    ],
)
def test_uncaptured_video_tuples_are_not_direct(request_: GenerateVideoRequest) -> None:
    route = choose_video_route(
        request_, flow_host="", proxy_configured=False, effective_max_credits=None
    )
    assert route is Route.UI


# --- Task 29: a bare t2v keyed by the account's selected model ------------------------

_OMNI_SELECTION = {"videoModelFamilyId": "macaron_cookie", "videoDuration": 4, "videoResolution": 4}


def test_only_the_measured_family_is_mapped() -> None:
    """Only Omni 1.2 Flash has a measured t2v key; a Veo family keys nothing (the UI path)."""
    assert VIDEO_FAMILY_MODELS == {"macaron_cookie": VideoModel.OMNI_1_2_FLASH}


@pytest.mark.parametrize("model", [None, VideoModel.OMNI_1_2_FLASH])
def test_mention_prompt_routes_ui_bare_and_explicit(model: VideoModel | None) -> None:
    """A mention resolves to a reference after launch, which the direct path cannot send."""
    request = GenerateVideoRequest(
        prompt="@Ada folds a paper boat",
        model=model,
        duration=4,
        resolution="360p",
        aspect=VideoAspect.PORTRAIT,
    )
    route = choose_video_route(
        request, flow_host="flow.google.com", proxy_configured=False, effective_max_credits=None
    )
    assert route is Route.UI


@pytest.mark.parametrize(
    ("aspect", "slot"), [(VideoAspect.PORTRAIT, 1), (VideoAspect.LANDSCAPE, 2)]
)
def test_selection_maps_to_measured_key_routes_direct(aspect: VideoAspect, slot: int) -> None:
    """Row 9: a bare t2v routes direct, and Omni 1.2 Flash 4 s 360p keys the measured tuple."""
    bare = GenerateVideoRequest(prompt="p", aspect=aspect)
    route = choose_video_route(
        bare, flow_host="flow.google.com", proxy_configured=False, effective_max_credits=None
    )
    assert route is Route.DIRECT
    resolved = selected_video_request(bare, _OMNI_SELECTION)
    assert resolved is not None
    assert (resolved.model, resolved.duration, resolved.resolution) == (
        VideoModel.OMNI_1_2_FLASH,
        4,
        "360p",
    )
    assert video_target(resolved) == VideoWireTarget("macaron_cookie_t2v_4s_360p", slot)


@pytest.mark.parametrize(
    "selection",
    [
        # Omni at a duration the allowlist does not carry
        {"videoModelFamilyId": "macaron_cookie", "videoDuration": 8, "videoResolution": 4},
        # a malformed duration is no duration, which no Omni key carries
        {"videoModelFamilyId": "macaron_cookie", "videoDuration": True, "videoResolution": 4},
    ],
)
def test_unmeasured_selection_routes_ui(selection: dict[str, object]) -> None:
    """Row 9: a mapped selection whose tuple is unmeasured has no key: the UI path."""
    resolved = selected_video_request(GenerateVideoRequest(prompt="p"), selection)
    assert resolved is not None
    assert video_target(resolved) is None


@pytest.mark.parametrize(
    "selection",
    [
        {"videoModelFamilyId": "abra", "videoDuration": 4, "videoResolution": 4},
        {"videoModelFamilyId": "veo_3_1_lite", "videoDuration": 4, "videoResolution": 4},
        {"videoModelFamilyId": "macaron_cookie", "videoDuration": 4, "videoResolution": 3},
        {"videoModelFamilyId": "macaron_cookie", "videoDuration": 4},
        {"videoDuration": 4, "videoResolution": 4},
        {"videoModelFamilyId": 7, "videoDuration": 4, "videoResolution": 4},
    ],
)
def test_unmapped_selection_resolves_to_nothing(selection: dict[str, object]) -> None:
    """An unknown family or resolution enum, or a malformed field, resolves to no request."""
    assert selected_video_request(GenerateVideoRequest(prompt="p"), selection) is None


def test_explicit_request_fields_win_over_the_selection() -> None:
    """``--duration`` / ``--resolution`` on a bare t2v are what Flow's UI would apply."""
    bare = GenerateVideoRequest(prompt="p", duration=8, resolution="720p")
    resolved = selected_video_request(bare, _OMNI_SELECTION)
    assert resolved is not None
    assert (resolved.duration, resolved.resolution) == (8, "720p")
    assert video_target(resolved) is None


@pytest.mark.parametrize(
    "request_",
    [
        GenerateVideoRequest(prompt="p", count=2),
        GenerateVideoRequest(prompt="p", reference_entities=("e1",)),
        GenerateVideoRequest(prompt="p", max_credits=50),
    ],
)
def test_bare_t2v_with_an_unmeasured_shape_routes_ui(request_: GenerateVideoRequest) -> None:
    """The selection keys the model only: the count, references and a cap still route."""
    route = choose_video_route(
        request_, flow_host="flow.google.com", proxy_configured=False, effective_max_credits=None
    )
    assert route is Route.UI


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"resolution": "720p"}, Route.UI),  # no measured t2v key is 720p
        ({"duration": 8}, Route.UI),  # nor 8 s
        ({"duration": 4, "resolution": "360p"}, Route.DIRECT),  # the measured key itself
        ({"duration": 4}, Route.DIRECT),
        ({"resolution": "360p"}, Route.DIRECT),
    ],
)
def test_bare_t2v_with_unmeasurable_explicit_fields_routes_ui_before_launch(
    fields: dict[str, object], expected: Route
) -> None:
    """An explicit ``--duration`` / ``--resolution`` that no measured key carries cannot be
    keyed from any selection, so the route is UI before launch (no headless launch that
    ends ``NotSent`` and relaunches headed)."""
    request = GenerateVideoRequest(prompt="p", **fields)  # type: ignore[arg-type]
    route = choose_video_route(
        request, flow_host="flow.google.com", proxy_configured=False, effective_max_credits=None
    )
    assert route is expected


# --- #1554: local reference files as the only reason for the UI path ------------------------


def _local_sha() -> str:
    return "0" * 64


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"ref_paths": (Path("a.jpg"),)}, True),
        (
            {
                "refs": (
                    ImageRef(
                        name="m", local_path="a.jpg", local_sha256=_local_sha(), in_project=True
                    ),
                )
            },
            True,
        ),
        # A catalogued file from another project is a foreign UUID reference.
        (
            {"refs": (ImageRef(name="m", local_path="a.jpg", local_sha256=_local_sha()),)},
            False,
        ),
        # The direct rules for references still apply (count, model).
        # Headless was measured with one local file and nano2 only (#1554).
        ({"ref_paths": (Path("a.jpg"), Path("b.jpg"))}, False),
        ({"ref_paths": (Path("a.jpg"),), "model": ImageModel.GEM_PIX_2}, False),
        *(
            (
                {
                    "ref_paths": (Path("a.jpg"),),
                    "model": model,
                    "aspect": ImageAspect.PORTRAIT,
                    "count": 1,
                },
                False,
            )
            for model in ImageModel
            if model is not ImageModel.NARWHAL
        ),
        (
            {
                "ref_paths": (Path("a.jpg"),),
                "model": ImageModel.GEM_PIX_2,
                "aspect": ImageAspect.LANDSCAPE,
            },
            False,
        ),
        ({"refs": (ImageRef(name="m"),)}, False),  # a bare UUID ref is not a local file
        ({"ref_paths": (Path("a.jpg"),), "reference_entities": ("c",)}, False),
        # A character passed by name only is still a character.
        ({"ref_paths": (Path("a.jpg"),), "reference_entity_names": ("Alice",)}, False),
        ({"ref_paths": (Path("a.jpg"),), "model": ImageModel.IMAGEN_3_5}, False),
        ({}, False),  # no reference at all
    ],
)
def test_local_file_refs_only(
    monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, Any], expected: bool
) -> None:
    from gflow_cli.api.transports.direct_http._route import local_file_refs_only

    for key in ("GFLOW_CLI_FLOW_HOST", "GFLOW_CLI_UI_MODE", "GFLOW_CLI_TRANSPORT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)
    reset_settings()
    assert local_file_refs_only(GenerateImageRequest(prompt="a cube", **kwargs)) is expected


@pytest.mark.parametrize(
    ("setting", "launched", "local", "expected"),
    [
        # The measured surface launched headless under auto: its UI fallback stays headless.
        ("auto", BrowserVisibility.HEADLESS, True, VisibilitySetting.HEADLESS),
        # Launched headed (a new project): the fallback keeps auto's headed UI.
        ("auto", BrowserVisibility.HEADED, True, VisibilitySetting.AUTO),
        # Not the measured surface: unchanged.
        ("auto", BrowserVisibility.HEADLESS, False, VisibilitySetting.AUTO),
        # An explicit setting is never changed.
        ("headed", BrowserVisibility.HEADLESS, True, VisibilitySetting.HEADED),
    ],
)
def test_image_fallback_setting(
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    launched: BrowserVisibility,
    local: bool,
    expected: VisibilitySetting,
) -> None:
    from gflow_cli.api._flow_generation import image_fallback_setting

    for key in ("GFLOW_CLI_FLOW_HOST", "GFLOW_CLI_UI_MODE", "GFLOW_CLI_TRANSPORT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)
    reset_settings()
    request = GenerateImageRequest(prompt="a cube", ref_paths=(Path("a.jpg"),) if local else ())
    assert image_fallback_setting(setting, launched, request) is expected


@pytest.mark.parametrize(
    ("setting", "launched", "cap", "resolution", "expected"),
    [
        # A capped measured-shape t2v launched headless keeps headless on the UI fallback.
        ("auto", BrowserVisibility.HEADLESS, 10, "360p", VisibilitySetting.HEADLESS),
        # Launched headed, uncapped, or an unmeasured shape: the setting is unchanged.
        ("auto", BrowserVisibility.HEADED, 10, "360p", VisibilitySetting.AUTO),
        ("auto", BrowserVisibility.HEADLESS, None, "360p", VisibilitySetting.AUTO),
        ("auto", BrowserVisibility.HEADLESS, 10, "720p", VisibilitySetting.AUTO),
        ("headed", BrowserVisibility.HEADLESS, 10, "360p", VisibilitySetting.HEADED),
    ],
)
def test_video_fallback_setting(
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    launched: BrowserVisibility,
    cap: int | None,
    resolution: str,
    expected: VisibilitySetting,
) -> None:
    from gflow_cli.api._flow_generation import video_fallback_setting

    for key in ("GFLOW_CLI_FLOW_HOST", "GFLOW_CLI_UI_MODE", "GFLOW_CLI_TRANSPORT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)
    reset_settings()
    request = GenerateVideoRequest(
        prompt="a harbour",
        mode=Mode.T2V,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
        resolution=resolution,
        aspect=VideoAspect.PORTRAIT,
        max_credits=cap,
    )
    assert video_fallback_setting(setting, launched, request) is expected


@pytest.mark.parametrize(
    ("launched", "refs", "expected"),
    [
        (BrowserVisibility.HEADLESS, 1, VisibilitySetting.HEADLESS),
        (BrowserVisibility.HEADLESS, 2, VisibilitySetting.AUTO),
        (BrowserVisibility.HEADED, 1, VisibilitySetting.AUTO),
    ],
)
def test_video_fallback_setting_keeps_headless_r2v(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    launched: BrowserVisibility,
    refs: int,
    expected: VisibilitySetting,
) -> None:
    """A one-local-image r2v launched headless keeps it on the UI fallback (#1554)."""
    from gflow_cli.api._flow_generation import video_fallback_setting

    for key in ("GFLOW_CLI_FLOW_HOST", "GFLOW_CLI_UI_MODE", "GFLOW_CLI_TRANSPORT"):
        monkeypatch.delenv(key, raising=False)
    reset_settings()
    images = tuple(tmp_path / f"{i}.png" for i in range(refs))
    request = GenerateVideoRequest(prompt="a harbour", mode=Mode.R2V, reference_images=images)
    assert video_fallback_setting("auto", launched, request) is expected


@pytest.mark.parametrize(
    ("launched", "measured_run", "expected"),
    [
        (BrowserVisibility.HEADLESS, True, VisibilitySetting.HEADLESS),
        (BrowserVisibility.HEADLESS, False, VisibilitySetting.AUTO),
        (BrowserVisibility.HEADED, True, VisibilitySetting.AUTO),
    ],
)
def test_video_fallback_setting_keeps_a_measured_run_headless(
    monkeypatch: pytest.MonkeyPatch,
    launched: BrowserVisibility,
    measured_run: bool,
    expected: VisibilitySetting,
) -> None:
    """A caller that launched a measured headless UI surface (a plain movie) keeps that
    browser on the UI fallback, whatever its request (#1554)."""
    from gflow_cli.api._flow_generation import video_fallback_setting

    for key in ("GFLOW_CLI_FLOW_HOST", "GFLOW_CLI_UI_MODE", "GFLOW_CLI_TRANSPORT"):
        monkeypatch.delenv(key, raising=False)
    reset_settings()
    request = GenerateVideoRequest(prompt="a harbour", mode=Mode.T2V, duration=8)
    got = video_fallback_setting("auto", launched, request, measured_run=measured_run)
    assert got is expected


@pytest.mark.parametrize("scale", ["2k", "4k"])
def test_image_upscale_routes_direct_on_flow_google(scale: str) -> None:
    route = choose_image_upscale_route(scale, flow_host="auto", proxy_configured=False)
    assert route is Route.DIRECT


@pytest.mark.parametrize(
    ("scale", "flow_host", "proxy"),
    [("2k", "labs.google", False), ("2k", "auto", True), ("1k", "auto", False)],
)
def test_image_upscale_routes_ui_off_flow_google_or_unknown_scale(
    scale: str, flow_host: str, proxy: bool
) -> None:
    route = choose_image_upscale_route(scale, flow_host=flow_host, proxy_configured=proxy)
    assert route is Route.UI
