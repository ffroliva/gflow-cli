"""Read-only MCP twin of ``gflow doctor --composer`` (#1386)."""

from __future__ import annotations

from typing import Any

from gflow_cli.config import get_settings
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.server import server
from gflow_cli.services import doctor


@server.tool(
    name="gflow_doctor_composer",
    description=(
        "Report the composer on one flow.google.com project page load. Possible values are "
        "classic, direct_command (slash commands), agent_mode (Agent switch on), agent_panel "
        "(side panel open), agent_only (#799, text-to-image and text-to-video only) and unknown. "
        "This read-only check costs no credits. It opens the project in the profile's browser "
        "under the profile lease and clicks nothing on the project page. Browser startup may "
        "pick the profile's own account on Google's account chooser. "
        "Same verdict as `gflow doctor --composer PROJECT_ID`."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_doctor_composer(
    project: str,
    profile: str = common._DEFAULT_PROFILE,  # pyright: ignore[reportPrivateUsage]
) -> dict[str, Any]:
    """Name the composer of one project page load (#1386)."""
    if not project.strip():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid project", "project must not be empty or blank."
        )
    resolved = common._resolve_and_validate_profile(profile)  # pyright: ignore[reportPrivateUsage]
    if isinstance(resolved, dict):
        return resolved
    async with common._profile_lock(resolved):  # pyright: ignore[reportPrivateUsage]
        verdict = await doctor.read_composer(get_settings(), resolved, project)
    return {"status": "ok", "project": project, "composer": verdict}
