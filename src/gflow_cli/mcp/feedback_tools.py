"""MCP twin of ``gflow feedback`` (#1803): returns the issue draft and cannot file it."""

from __future__ import annotations

from typing import Any

from gflow_cli.config import get_settings
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.generation_params import bad_param
from gflow_cli.mcp.server import server
from gflow_cli.services.feedback import build_draft
from gflow_cli.services.incident_reader import read_manifest


@server.tool(
    name="gflow_feedback",
    description=(
        "Draft a GitHub issue from the newest local incident bundle, or from incident_id. "
        "Returns {status, title, body, url}: allow-listed metadata only (versions, OS, command "
        "and flag names, error class, exit code, Flow host), never a prompt, path, project or "
        "media id, token or error text; the incident id is a local correlation id. "
        "Reads local files only; sends no incident data and cannot file the issue. The url "
        "opens the repository's Bug report form prefilled; give it to the user, who reviews it "
        "before submitting."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_feedback(incident_id: str | None = None) -> dict[str, Any]:
    """Return the draft for one incident bundle, as ``gflow feedback --json`` does."""
    try:
        manifest = read_manifest(get_settings().home, incident_id)
    except ValueError as exc:
        return bad_param("Invalid incident id", f"{exc}.")
    from gflow_cli.cli_feedback import feedback_catalog  # the CLI tree is the catalog's source

    return {"status": "ok", **build_draft(manifest, feedback_catalog()).as_dict()}
