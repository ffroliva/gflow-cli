"""Read-only MCP tool for local media catalog lookups (#897)."""

from __future__ import annotations

import asyncio
from typing import Any

from gflow_cli.mcp import tools as common
from gflow_cli.mcp.server import server
from gflow_cli.services.media_recovery import check_media, describe_media, resolve_asset


@server.tool(
    name="gflow_check_media",
    description=(
        "Check a catalogued video media ID against Flow's own generation record without "
        "downloading the clip. Reports Flow's state and any existing local files."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_check_media(
    media_id: str,
    profile: str | None = None,
) -> dict[str, Any]:
    """Check Flow's status record and return the shared CLI result shape."""
    from gflow_cli.services.provider_media import refuse_provider_media

    refuse_provider_media([media_id], route="mcp.check_media")
    # The catalog row names the profile whose browser the check opens.
    owner = resolve_asset(media_id, profile=profile, route="mcp.check_media").profile_name
    async with common._profile_lock(owner):  # pyright: ignore[reportPrivateUsage]
        result = await check_media(media_id=media_id, profile=owner)
    return {"status": "ok", **result.as_dict()}


@server.tool(
    name="gflow_show_media",
    description=(
        "Show what the local catalog recorded for one image or video media ID: the original "
        "prompt, the submitted_prompt Flow received, and every prompt-tool step in order "
        "with its outcome (applied, skipped or truncated) and text. Does not contact Flow. "
        "Prompt text is null when GFLOW_CLI_HISTORY_PROMPTS=redacted. For Flow's own "
        "generation state use gflow_check_media."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_show_media(media_id: str, profile: str | None = None) -> dict[str, Any]:
    """Return the payload of ``gflow data media ID --json``."""
    record = await asyncio.to_thread(
        describe_media, media_id=media_id, profile=profile, route="mcp.show_media"
    )
    return {"status": "ok", **record}
