"""Read-only MCP twin of ``gflow data usage`` (#2000)."""

from __future__ import annotations

import asyncio
from typing import Any

from gflow_cli.mcp import tools as common
from gflow_cli.mcp.server import server
from gflow_cli.services.image_usage import collect_image_usage


@server.tool(
    name="gflow_image_usage",
    description=(
        "Count the images gflow generated per Flow daily-limit pool in the current 24-hour "
        "window, with the first use and the estimated reset. Read from the local catalog "
        "only: it is not Flow's quota, states no limit or remaining count, and misses "
        "generations made in the web app or on another machine, incomplete character creations, "
        "character images without a recorded model, image upscales, image layers and "
        "image svg. Weekly command totals are gflow_usage_stats."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_image_usage(profile: str | None = None) -> dict[str, Any]:
    """Return the payload of ``gflow data usage``; all profiles when ``profile`` is omitted."""
    return await asyncio.to_thread(collect_image_usage, profile)
