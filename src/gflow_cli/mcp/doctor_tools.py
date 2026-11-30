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
        "Report which composer Flow serves a profile on one flow.google.com project: classic, "
        "agent_mode (the Agent switch is on), agent_panel (the agent panel is open), agent_only "
        "(#799: text-to-image and text-to-video only) or unknown. Read-only and credit-free: it "
        "opens the project in the profile's browser under the profile lease and clicks nothing "
        "on the project page, so it never closes the panel or switches agent mode off; the usual "
        "browser startup may pick the profile's own account on Google's account chooser. One "
        "page load is a snapshot. "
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
