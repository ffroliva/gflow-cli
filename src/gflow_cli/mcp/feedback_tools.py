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
        "Returns {title, body, url, url_truncated}: allow-listed metadata only (versions, OS, "
        "command and flag names, error class, exit code, Flow host), never a prompt, path, id, "
        "token or error text. Reads local files only; sends nothing and cannot file the issue. "
        "Give the url to the user, who reviews the body in GitHub's form before submitting."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_feedback(incident_id: str | None = None) -> dict[str, Any]:
    """Return the draft for one incident bundle, as ``gflow feedback --json`` does."""
    try:
        manifest = read_manifest(get_settings().home, incident_id)
    except ValueError as exc:
        return bad_param("Invalid incident id", f"{exc}.")
    return {"status": "ok", **build_draft(manifest).as_dict()}
