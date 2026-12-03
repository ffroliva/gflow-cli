"""Read-only MCP tool for local media catalog lookups (#897)."""

from __future__ import annotations

from typing import Any

from gflow_cli.mcp import tools as common
from gflow_cli.mcp.server import server
from gflow_cli.services.media_recovery import inspect_media, resolve_asset


@server.tool(
    name="gflow_check_media",
    description=(
        "Read a media ID from the local catalog without contacting Flow or downloading. "
        "With check=true, reports generated_and_stored, still_running, failed, or no_record. "
        "With check=false, returns the recorded media metadata."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_check_media(
    media_id: str,
    profile: str | None = None,
    check: bool = False,
) -> dict[str, Any]:
    """Inspect local media metadata or report its cataloged generation status."""
    if check:
        return inspect_media(media_id, profile=profile)
    asset = resolve_asset(media_id, profile=profile, route="data.media")
    return {
        "status": "ok",
        "media_id": asset.flow_media_id,
        "profile": asset.profile_name,
        "project_id": asset.flow_project_id,
        "kind": asset.kind.value,
        "catalog_status": asset.status,
    }
