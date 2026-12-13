"""MCP tools ``gflow_decompose_image_layers`` and ``gflow_generate_svg_layers``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal, TypeVar

import click
import structlog

from gflow_cli._cli_helpers import client_visibility
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.generation_route import Route
from gflow_cli.api.image import Aspect
from gflow_cli.api.image_layers import (
    MAX_SVG_IMAGE_INPUTS,
    default_run_dir,
    input_stem,
    layers_payload,
    svg_payload,
    validate_svg_image_count,
)
from gflow_cli.api.video import is_media_uuid
from gflow_cli.config import get_settings
from gflow_cli.errors import ConfigurationError
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.generation_params import browser_visibility as _browser_visibility
from gflow_cli.mcp.server import server
from gflow_cli.services.provider_media import refuse_provider_media
from gflow_cli.worker.daemon import with_browser_visibility

log = structlog.get_logger(__name__)

_T = TypeVar("_T")
_SVG_ASPECT_CHOICES = ("1:1", "9:16", "16:9", "3:4", "4:3")
_AspectParam = Literal["1:1", "9:16", "16:9", "3:4", "4:3"] | None
_SvgToolInputs = tuple[Path | str | None, tuple[Path | str, ...], Aspect | None]


def _validate_image_arg(raw: str, *, title: str) -> tuple[Path | str | None, dict[str, Any] | None]:
    if is_media_uuid(raw):
        refuse_provider_media([raw], route="mcp.image_layers")
        return raw, None
    resolved, err = common._resolve_image_path(raw, title=title, label="Image path")  # pyright: ignore[reportPrivateUsage]
    if err is not None:
        return None, err
    assert resolved is not None
    return Path(resolved), None


def _confine_out_dir(
    raw_dir: str | None, kind: str, stem: str
) -> tuple[Path | None, dict[str, Any] | None]:
    settings = get_settings()
    try:
        root = (
            common._confine_to_output_dir(raw_dir)  # pyright: ignore[reportPrivateUsage]
            if raw_dir is not None
            else settings.output_dir
        )
    except ValueError as exc:
        return None, common._bad_param("Invalid out_dir", str(exc))  # pyright: ignore[reportPrivateUsage]
    if raw_dir is not None:
        return root, None
    return default_run_dir(root, kind, stem), None


def _default_mcp_project(
    project: str | None, profile: str
) -> tuple[str | None, dict[str, Any] | None]:
    if project is not None:
        return project, None
    from gflow_cli._cli_helpers import default_project  # noqa: PLC0415

    try:
        return default_project(None, None, profile), None
    except click.UsageError as exc:
        return None, common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Default Project Belongs To Another Profile", exc.message
        )


def _validate_svg_tool_args(
    *,
    aspect: str | None,
    image: str | None,
    reference_images: list[str] | None,
) -> tuple[_SvgToolInputs | None, dict[str, Any] | None]:
    if aspect is not None and aspect not in _SVG_ASPECT_CHOICES:
        return None, common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Aspect Ratio",
            f"Unsupported SVG aspect ratio {aspect!r}; choose from {list(_SVG_ASPECT_CHOICES)}",
        )
    aspect_enum = Aspect.from_cli(aspect) if aspect is not None else None
    base_img: Path | str | None = None
    if image is not None:
        base_img, img_err = _validate_image_arg(image, title="Invalid Base Image")
        if img_err is not None:
            return None, img_err
    ref_list: list[Path | str] = []
    for raw_ref in reference_images or ():
        ref_item, ref_err = _validate_image_arg(raw_ref, title="Invalid Reference Image")
        if ref_err is not None:
            return None, ref_err
        assert ref_item is not None
        ref_list.append(ref_item)
    try:
        validate_svg_image_count(base_img, ref_list)
    except ConfigurationError as exc:
        return None, common._bad_param("Too Many Input Images", exc.detail)  # pyright: ignore[reportPrivateUsage]
    return (base_img, tuple(ref_list), aspect_enum), None


async def _run_on_flow(  # noqa: PLR0913
    *,
    tool: str,
    profile: str,
    project: str | None,
    visibility: str | None,
    title: str,
    op: Callable[[FlowApiClient, str], Awaitable[_T]],
) -> tuple[_T, ProjectInfo] | dict[str, Any]:
    """Resolve the profile and project, take a rate-limit token and the profile lock, run *op*."""
    resolved_profile = common._resolve_and_validate_profile(profile)  # pyright: ignore[reportPrivateUsage]
    if isinstance(resolved_profile, dict):
        return resolved_profile
    resolved_project, proj_pin_err = _default_mcp_project(project, resolved_profile)
    if proj_pin_err is not None:
        return proj_pin_err
    settings = with_browser_visibility(get_settings(), common._visibility_setting(visibility))  # pyright: ignore[reportPrivateUsage]
    client_vis = (
        client_visibility(settings)
        if resolved_project is None
        else client_visibility(settings, (Route.DIRECT,))
    )
    if not await common._rate_limiter.acquire():  # pyright: ignore[reportPrivateUsage]
        log.warning("mcp.tool.rate_limited", tool=tool)
        return common._rate_limited_envelope()  # pyright: ignore[reportPrivateUsage]
    async with (
        common._profile_lock(resolved_profile),  # pyright: ignore[reportPrivateUsage]
        FlowApiClient(
            profile_dir=settings.profile_subdir(resolved_profile),
            visibility=client_vis,
            out_dir=settings.output_dir,
            settings=settings,
        ) as client,
    ):
        proj = (
            ProjectInfo(project_id=resolved_project, title=title)
            if resolved_project is not None
            else await client.create_project(title=title)
        )
        return await op(client, proj.project_id), proj


@server.tool(
    name="gflow_decompose_image_layers",
    description=(
        "Split one flat image (local PNG/JPEG/WebP/GIF path or existing Flow media UUID) into "
        "full-canvas layers (inpainted Layer 0 background + transparent RGBA foreground PNGs) "
        "in a single flow.google.com request (Nano Banana 3 Image Extract, 0 Veo credits, "
        "requires a paid Google AI plan). Optional prompt guides how elements are separated. "
        "out_dir, if given, must resolve inside the configured output directory."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_decompose_image_layers(  # noqa: PLR0913
    source: str,
    prompt: str | None = None,
    project: str | None = None,
    out_dir: str | None = None,
    profile: str = common._DEFAULT_PROFILE,  # pyright: ignore[reportPrivateUsage]
    browser_visibility: common.BrowserVisibilityParam = None,
) -> dict[str, Any]:
    """Split a flat image into aligned background and transparent foreground PNG layers."""
    vis = _browser_visibility(browser_visibility)
    if isinstance(vis, dict):
        return vis
    if (proj_err := common._validate_project(project)) is not None:  # pyright: ignore[reportPrivateUsage]
        return proj_err
    resolved_src, src_err = _validate_image_arg(source, title="Invalid Source Image")
    if src_err is not None or resolved_src is None:
        assert src_err is not None
        return src_err
    target_dir, dir_err = _confine_out_dir(out_dir, "layers", input_stem(resolved_src, "layers"))
    if dir_err is not None or target_dir is None:
        assert dir_err is not None
        return dir_err
    clean_prompt = prompt.strip() if isinstance(prompt, str) and prompt.strip() else None
    outcome = await _run_on_flow(
        tool="gflow_decompose_image_layers",
        profile=profile,
        project=project,
        visibility=vis,
        title="gflow-cli layers",
        op=lambda client, project_id: client.decompose_image_layers(
            resolved_src, project_id=project_id, prompt=clean_prompt, out_dir=target_dir
        ),
    )
    if isinstance(outcome, dict):
        return outcome
    result, proj = outcome
    return layers_payload(result, target_dir, proj.title_warnings())


@server.tool(
    name="gflow_generate_svg_layers",
    description=(
        "Generate a structured layered SVG on flow.google.com from a prompt and optional base "
        f"image / reference images (up to {MAX_SVG_IMAGE_INPUTS} combined inputs; 0 Veo credits, "
        "requires a paid Google AI plan). Outputs semantic <g> layers, editable <text>, and "
        "aligned RGBA PNG layers written next to the SVG (or embedded via data: URIs when "
        "embed=True). out_dir must resolve inside the configured output directory."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_generate_svg_layers(  # noqa: PLR0913
    prompt: str,
    aspect: _AspectParam = None,
    image: str | None = None,
    reference_images: list[str] | None = None,
    embed: bool = False,
    project: str | None = None,
    out_dir: str | None = None,
    profile: str = common._DEFAULT_PROFILE,  # pyright: ignore[reportPrivateUsage]
    browser_visibility: common.BrowserVisibilityParam = None,
) -> dict[str, Any]:
    """Generate a layered SVG with vector groups/text and transparent layer rasters."""
    clean_prompt = prompt.strip()
    if not clean_prompt:
        return common._bad_param("Invalid Prompt", "prompt must not be empty.")  # pyright: ignore[reportPrivateUsage]
    vis = _browser_visibility(browser_visibility)
    if isinstance(vis, dict):
        return vis
    if (proj_err := common._validate_project(project)) is not None:  # pyright: ignore[reportPrivateUsage]
        return proj_err
    validated, inputs_err = _validate_svg_tool_args(
        aspect=aspect, image=image, reference_images=reference_images
    )
    if inputs_err is not None or validated is None:
        assert inputs_err is not None
        return inputs_err
    base_img, ref_items, aspect_enum = validated
    target_dir, dir_err = _confine_out_dir(out_dir, "svg", input_stem(base_img, "svg"))
    if dir_err is not None or target_dir is None:
        assert dir_err is not None
        return dir_err
    outcome = await _run_on_flow(
        tool="gflow_generate_svg_layers",
        profile=profile,
        project=project,
        visibility=vis,
        title="gflow-cli svg",
        op=lambda client, project_id: client.generate_svg_layers(
            clean_prompt,
            project_id=project_id,
            aspect=aspect_enum,
            base_image=base_img,
            references=ref_items,
            out_dir=target_dir,
            embed=embed,
        ),
    )
    if isinstance(outcome, dict):
        return outcome
    result, proj = outcome
    return svg_payload(result, target_dir, proj.title_warnings())
