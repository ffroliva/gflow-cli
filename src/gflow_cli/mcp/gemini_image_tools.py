"""MCP adapter for Gemini API image requests."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from gflow_cli.api.image import Aspect
from gflow_cli.api.video import is_media_uuid
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.generation_params import bad_param
from gflow_cli.services.api_image_generation import API_MODELS
from gflow_cli.services.image_ports import GEMINI_PROFILE
from gflow_cli.services.mentions import parse_mentions
from gflow_cli.worker import codec


async def generate_gemini_image(
    *,
    provider: str,
    prompt: str,
    model: str,
    aspect: str,
    count: int,
    reference_images: list[str] | None,
    profile: str,
    project: str | None,
    project_name: str | None,
    reference_entities: list[str] | None,
    reference_entity_names: list[str] | None,
    tools: list[dict[str, Any]] | None,
    instructions: list[str] | None,
    ui_mode: str | None,
    thinking_level: str | None,
    resolution: str | None,
    browser_visibility: str | None,
    output_file: str | None,
    wait: bool,
    idempotency_key: str | None,
    rate_limited: Callable[[], Awaitable[dict[str, Any] | None]],
) -> dict[str, Any]:
    """Validate Gemini's narrower input surface and queue without Flow resolution."""
    if provider.lower() != "gemini":
        return bad_param(
            "Invalid provider", f"Expected one of ['flow', 'gemini'], got {provider!r}."
        )
    values = {  # the Flow-only parameters, by MCP name, in the order the refusal lists them
        "reference_entities": reference_entities,
        "reference_entity_names": reference_entity_names,
        "instructions": instructions,
        "ui_mode": ui_mode is not None,
        "thinking_level": thinking_level is not None,
        "resolution": resolution is not None,
        "tools": tools,
        "@Name mentions": parse_mentions(prompt),
        "profile": profile != "default",
        "project": project is not None,
        "project_name": project_name is not None,
        "browser_visibility": browser_visibility is not None,
    }
    refused = [name for name, value in values.items() if value]
    if refused:
        return bad_param(
            "Flow Parameter With Gemini Provider",
            f"The Gemini API provider does not support {', '.join(refused)}.",
        )
    payload: dict[str, Any] = {
        "prompt": prompt,
        "provider": "gemini",
        "model": model,
        "aspect": aspect,
        "count": count,
    }
    if reference_images:
        ref_data, error = common._resolve_image_references(reference_images)  # pyright: ignore[reportPrivateUsage]
        if error is not None:
            return error
        assert ref_data is not None
        paths = iter(ref_data["ref_paths"])
        # The typed order, with paths made absolute; the worker sends the images in it.
        payload["references"] = [
            ref if is_media_uuid(ref) else next(paths) for ref in reference_images
        ]
        payload.update(ref_data)
    if (invalid := _invalid_request(payload)) is not None:
        return invalid
    if (limited := await rate_limited()) is not None:
        return limited
    if output_file is not None:
        payload["output_file"] = output_file
    result = await common._run_generation_task(
        profile=GEMINI_PROFILE,
        task_type="i2i" if reference_images else "t2i",
        payload=payload,
        wait=wait,
        idempotency_key=idempotency_key,
    )
    result["params"] = {
        "prompt": prompt,
        "model": model,
        "aspect": aspect,
        "count": count,
        "reference_images": reference_images,
        "provider": "gemini",
        "profile": GEMINI_PROFILE,
        "tools": tools or [],
        "tool_specs": [],
        "requested_profile": profile,
        "project": project,
    }
    return result


def _invalid_request(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Decode the payload as the worker will, so a request it would refuse is never queued."""
    try:
        Aspect.from_cli(payload["aspect"])  # the decoder reads an empty aspect as the default
        request = codec.build_image_request(payload)
    except (KeyError, TypeError, ValueError) as exc:
        return bad_param("Invalid Gemini Image Request", str(exc))
    if request.model not in API_MODELS:
        return bad_param(
            "Invalid Gemini Image Request",
            f"The model {payload['model']!r} is not available through the Gemini API.",
        )
    return None
