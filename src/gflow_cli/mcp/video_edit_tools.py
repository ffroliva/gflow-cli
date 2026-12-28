"""MCP tool ``gflow_edit_video`` — video-to-video editing on ``flow.google.com``."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import structlog
from pydantic import Field

from gflow_cli.api.transports.migrated_video_edit import (
    refuse_count_on_existing_clip,
    refuse_references_on_existing_clip,
)
from gflow_cli.api.video import (
    EDIT_DEFAULT_MODEL,
    Aspect,
    EditVideoRequest,
    VideoModel,
    is_media_uuid,
)
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.generation_params import checked_prompt_files
from gflow_cli.mcp.idempotency import IdempotencyKeyParam
from gflow_cli.mcp.out_file import OutFileParam, checked_input
from gflow_cli.mcp.server import server

# One source, reference and project resolution for both clip tools, so they cannot drift.
from gflow_cli.mcp.video_extend_tools import (
    _resolve_extend_project,  # pyright: ignore[reportPrivateUsage]
    _resolve_ordered_references,  # pyright: ignore[reportPrivateUsage]
    _validate_extend_source,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.services.provider_media import refuse_provider_media

log = structlog.get_logger()


def _validate_edit_options(  # noqa: PLR0913
    *,
    source_frag: dict[str, str],
    prompt: str,
    model: str,
    aspect: str | None,
    resolution: str | None,
    count: int,
    reference_images: list[str] | None,
    max_credits: int | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The request's own rules (:class:`EditVideoRequest`), as an envelope, before the queue."""
    norm_res = resolution.lower() if resolution is not None else None
    try:
        EditVideoRequest(
            prompt=prompt,
            source_video=Path(source_frag["source_video"])
            if "source_video" in source_frag
            else None,
            source_media_id=source_frag.get("source_media_id"),
            reference_images=tuple(Path(ref) for ref in reference_images or ()),
            model=VideoModel.from_cli(model) or EDIT_DEFAULT_MODEL,
            aspect=Aspect.from_cli(aspect) if aspect is not None else None,
            resolution=norm_res,
            count=count,
            max_credits=max_credits,
        )
    except ValueError as exc:
        return None, common._bad_param("Invalid Video Edit Request", str(exc))  # pyright: ignore[reportPrivateUsage]
    return {"model": model, "aspect": aspect, "resolution": norm_res, "count": count}, None


def _build_edit_payload(
    *,
    source_frag: dict[str, str],
    prompt: str,
    opts: dict[str, Any],
    reference_images: list[str] | None,
    tool_specs: tuple[str, ...],
    project: str | None,
    project_name: str | None,
    output: str | None,
    max_credits: int | None,
    profile: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    payload: dict[str, Any] = {
        "prompt": prompt,
        "model": opts["model"],
        "count": opts["count"],
        **source_frag,
    }
    for key, val in (
        ("aspect", opts["aspect"]),
        ("resolution", opts["resolution"]),
        ("project_id", project),
        ("project_name", project_name),
        ("output_file", output),
        ("max_credits", max_credits),
        ("tool_specs", list(tool_specs) if tool_specs else None),
        ("prompt_files", checked_prompt_files(prompt, tool_specs)[0] or None),
    ):
        if val is not None:
            payload[key] = val
    if reference_images:
        ordered, err = _resolve_ordered_references(reference_images, profile)
        if err is not None:
            return None, err
        assert ordered is not None
        payload["reference_images"] = ordered
    return payload, None


def _confine_numbered_outputs(resolved: str | None, count: int) -> dict[str, Any] | None:
    if resolved is None:
        return None
    from gflow_cli.errors import ConfigurationError  # noqa: PLC0415
    from gflow_cli.paths import validate_output_target  # noqa: PLC0415

    try:
        # The worker's check: numbered from ``resolved`` (the paths written) and confined
        # resolved-to-resolved, so a mapped drive's UNC form stays inside (#2150).
        validate_output_target(Path(resolved), count, output_root=common.get_settings().output_dir)
    except ConfigurationError as exc:
        return common._bad_param("Invalid Output", str(exc))  # pyright: ignore[reportPrivateUsage]
    return None


def _preflight_edit_inputs(  # noqa: PLR0913
    *,
    source: str,
    prompt: str,
    model: str,
    aspect: str | None,
    resolution: str | None,
    count: int,
    reference_images: list[str] | None,
    max_credits: int | None,
    project: str | None,
    out_file: str | None,
) -> tuple[tuple[dict[str, str], dict[str, Any], str | None] | None, dict[str, Any] | None]:
    for value in (source, *(reference_images or ())):
        if not is_media_uuid(value) and (refusal := checked_input(value)[1]):
            return None, common._bad_param("Invalid Input", f"Input {refusal}")  # pyright: ignore[reportPrivateUsage]
    if (proj_err := common._validate_project(project)) is not None:  # pyright: ignore[reportPrivateUsage]
        return None, proj_err
    if isinstance(resolved := common._resolve_out_file(out_file, local_only=True), dict):  # pyright: ignore[reportPrivateUsage]
        return None, resolved
    source_frag, src_err = _validate_extend_source(source)
    if src_err is not None:
        return None, src_err
    assert source_frag is not None
    opts, opt_err = _validate_edit_options(
        source_frag=source_frag,
        prompt=prompt,
        model=model,
        aspect=aspect,
        resolution=resolution,
        count=count,
        reference_images=reference_images,
        max_credits=max_credits,
    )
    if opt_err is not None:
        return None, opt_err
    assert opts is not None
    if (derived_err := _confine_numbered_outputs(resolved, opts["count"])) is not None:
        return None, derived_err
    return (source_frag, opts, resolved), None


@server.tool(
    name="gflow_edit_video",
    description=(
        "Edit an existing video (local .mp4/.mov/.m4v/.3gp/.avi file or Flow clip media UUID) "
        "with a text prompt on flow.google.com, plus 0-5 reference_images and optional count "
        "(1-4 variants in one submit) for a local file only (Omni models only, default omni-1.2). "
        "On an existing clip Flow may offer no model choice; a model it does not show is "
        "refused (exit 11, nothing submitted). "
        "max_credits uses Flow's pre-submit quote as a hard cap and refuses missing or over-limit "
        "quotes. Local files support optional aspect ('16:9'/'9:16'), resolution "
        "('360p'/'720p'), and count (1-4); existing Flow media UUIDs require project (or a "
        "catalogued UUID), preserve source aspect at 720p, and refuse reference_images (exit 11) "
        "or count > 1 (exit 36): download the clip with gflow data download and pass the file. "
        "out_file, if given, must resolve inside the configured output directory. "
        "Returns local file path(s) in files. Above count 1 it adds ordered results[], "
        "requested, returned and failed_count; pending_count, partial, missing_media_ids and "
        "fallback_files (a clip left at its download path) appear when they apply; warnings "
        "may carry model_retiring or project_title_unconfirmed."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_edit_video(  # noqa: PLR0913
    source: str,  # NOSONAR(S107) - one parameter per tool argument
    prompt: str,
    reference_images: list[str] | None = None,
    model: str = "omni-1.2",
    aspect: str | None = None,
    resolution: str | None = None,
    count: Annotated[int, Field(ge=1, le=4)] = 1,
    max_credits: Annotated[int | None, Field(ge=0)] = None,
    tools: common._ToolsParam = None,  # pyright: ignore[reportPrivateUsage]
    profile: str = common._DEFAULT_PROFILE,  # pyright: ignore[reportPrivateUsage]
    project: str | None = None,
    project_name: str | None = None,
    out_file: OutFileParam = None,
    wait: common._WaitParam = True,  # pyright: ignore[reportPrivateUsage]
    idempotency_key: IdempotencyKeyParam = None,
) -> dict[str, Any]:
    """Edit a local video file or Flow clip UUID via Flow's V2V edit surface.

    Flow's upload-rights confirmation (exit 46) returns ``next_action: "consent"`` (another
    dialog is 27, ``none``; one already open, ``fix_input``): for the source video, ask the
    account owner to run ``gflow auth accept-upload-terms`` in a terminal (never run it
    yourself); for a reference image, ask them to accept it once in Flow. The error's
    ``remediation_hint`` names which.
    """
    checked, pre_err = _preflight_edit_inputs(
        source=source,
        prompt=prompt,
        model=model,
        aspect=aspect,
        resolution=resolution,
        count=count,
        reference_images=reference_images,
        max_credits=max_credits,
        project=project,
        out_file=out_file,
    )
    if pre_err is not None:
        return pre_err
    assert checked is not None
    source_frag, opts, output = checked
    if (source_media_id := source_frag.get("source_media_id")) is not None:
        refuse_provider_media([source_media_id], route="mcp.video.edit")
    # The CLI's and the worker's refusals, before the queue (charged no).
    refuse_references_on_existing_clip(source_frag.get("source_media_id"), reference_images or [])
    refuse_count_on_existing_clip(source_frag.get("source_media_id"), count)
    adapted = common._adapt_tools(tools, category="video", prompt=prompt)  # pyright: ignore[reportPrivateUsage]
    if isinstance(adapted, dict):
        return adapted
    if not await common._rate_limiter.acquire():  # pyright: ignore[reportPrivateUsage]
        log.warning("mcp.tool.rate_limited", tool="gflow_edit_video")
        return common._rate_limited_envelope()  # pyright: ignore[reportPrivateUsage]
    resolved_profile = common._resolve_and_validate_profile(profile)  # pyright: ignore[reportPrivateUsage]
    if isinstance(resolved_profile, dict):
        return resolved_profile
    project, proj_err = _resolve_extend_project(
        project, project_name, resolved_profile, source_frag, verb="Editing"
    )
    if proj_err is not None:
        return proj_err
    payload, payload_err = _build_edit_payload(
        source_frag=source_frag,
        prompt=prompt,
        opts=opts,
        reference_images=reference_images,
        tool_specs=adapted,
        project=project,
        project_name=project_name,
        output=output,
        max_credits=max_credits,
        profile=resolved_profile,
    )
    if payload_err is not None:
        return payload_err
    assert payload is not None
    result = await common._run_generation_task(  # pyright: ignore[reportPrivateUsage]
        profile=resolved_profile,
        task_type="edit",
        payload=payload,
        wait=wait,
        idempotency_key=idempotency_key,
    )
    result["params"] = {
        "source": source,
        "prompt": prompt,
        "reference_images": reference_images or [],
        "model": model,
        "aspect": aspect,
        "resolution": opts["resolution"],
        "count": count,
        "max_credits": max_credits,
        "tools": tools or [],
        "tool_specs": list(adapted),
        "profile": resolved_profile,
        "requested_profile": profile,
        "project": project,
        "project_name": project_name,
    }
    return result


__all__ = ["gflow_edit_video"]
