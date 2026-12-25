"""MCP twin of ``gflow reconcile <id>`` (#1199)."""

from __future__ import annotations

from typing import Any

from gflow_cli.mcp import tools as common
from gflow_cli.mcp.server import server
from gflow_cli.services.reconcile import reconcile_task


# No profile lock: the read opens no browser, and a running job may hold the lock for minutes.
@server.tool(
    name="gflow_reconcile_task",
    description=(
        "Settle a wait=false job whose outcome gflow lost (a task cancelled or interrupted "
        "after its submit) by reading its Flow project. 0 credits: submits and downloads "
        "nothing. outcome is completed, failed, running (try again later), unknown (Flow's "
        "listing proves nothing; the job may still have been charged) or null (nothing to "
        "settle). Single image and video jobs only. A cancelled task still reads cancelled in "
        "tasks/get; outcome and charged say what Flow did."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_reconcile_task(task_id: str) -> dict[str, Any]:
    """Return the outcome members of ``gflow reconcile ID --json``. An unsettled job is an
    answer here (``status: ok``); the CLI adds an ``error`` and exits 26."""
    result = await reconcile_task(task_id)
    return {"status": "ok", **result.as_dict()}
