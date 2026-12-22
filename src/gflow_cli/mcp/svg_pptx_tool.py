"""MCP adapter for credit-free SVG to PowerPoint conversion."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from gflow_cli.mcp.out_file import checked_input, is_network_path
from gflow_cli.mcp.server import server
from gflow_cli.services.svg_pptx import limits, svg_pptx_result_payload
from gflow_cli.services.svg_pptx.wiring import build_converter


def _guarded(fn: Any) -> Any:
    """Import the shared error funnel only after MCP tool registration completes."""
    from functools import wraps

    @wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        from gflow_cli.mcp.tools import _guarded as guarded  # pyright: ignore[reportPrivateUsage]

        return await guarded(fn)(*args, **kwargs)

    wrapper.__gflow_guarded__ = True  # type: ignore[attr-defined]
    return wrapper


@server.tool(
    name="gflow_svg_to_pptx",
    description=(
        "Convert local SVG files (for example from gflow_generate_svg_layers) into an editable "
        "PowerPoint deck, one slide per SVG: text boxes, native shapes and pictures. This is "
        "local, credit-free processing that needs the optional python-pptx dependency "
        "(pip install 'gflow-cli[pptx]'); out_file must end in .pptx, be inside the configured "
        "output directory and not exist yet. Takes at most "
        f"{limits.MAX_SVGS} SVG files ({limits.MAX_SVG_BYTES // 2**20} MiB each), and a slide may "
        f"hold at most {limits.MAX_OBJECTS_PER_SLIDE:,} drawn objects. Unsupported effects are "
        "listed under `degraded`."
    ),
)
@_guarded
async def gflow_svg_to_pptx(svgs: list[str], out_file: str) -> dict[str, Any]:
    """Convert layered SVG files into one .pptx without Flow calls or credits.

    Args:
        svgs: Local SVG file paths, one slide each, in order. Images referenced by an SVG
            load only from its own folder or from data: URIs.
        out_file: Required .pptx destination, relative to the configured output directory.
    """
    from gflow_cli.mcp.tools import (
        _bad_param,  # pyright: ignore[reportPrivateUsage]
        _resolve_out_file,  # pyright: ignore[reportPrivateUsage]
    )

    if not svgs:
        return _bad_param("Missing Input", "'svgs' needs at least one SVG file path.")
    if len(svgs) > limits.MAX_SVGS:
        return _bad_param(
            "Too Many Inputs",
            f"'svgs' takes at most {limits.MAX_SVGS} files (more than {limits.MAX_SVGS} SVG "
            f"files given: {len(svgs)}).",
        )
    network = next((v for v in svgs if is_network_path(v)), None)
    if network is not None:  # refused before any filesystem call can open a network share
        return _bad_param(
            "Network Path", f"SVG path {network!r} is a network (UNC) path; use a local file."
        )
    allowed: list[str] = []
    for value in svgs:
        path, refusal = checked_input(value)
        if refusal:
            return _bad_param("Invalid Input", f"SVG path {refusal}")
        allowed.append(path)
    destination = _resolve_out_file(out_file)
    if isinstance(destination, dict):
        return destination
    if destination is None:
        return _bad_param("Missing Output", "'out_file' is required.")
    output = Path(destination)
    paths = [Path(value).expanduser() for value in allowed]
    missing = [str(p) for p in paths if not p.is_file()]
    if missing:
        return _bad_param("Missing Input", f"SVG file not found: {missing[0]}")
    result = await asyncio.to_thread(build_converter(), paths, output)
    return svg_pptx_result_payload(result)
