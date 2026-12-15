"""`gflow data usage` and `gflow_image_usage` over one isolated catalog (#2000).

Console script and stdio MCP server, a seeded catalog, no Flow account, no browser.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gflow_cli.config import get_settings
from gflow_cli.data.models import OperationKind
from tests.data.test_image_usage import NB3, record

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_data]


@pytest.mark.asyncio
async def test_usage_through_console_script_and_mcp() -> None:
    exe = shutil.which("gflow", path=str(Path(sys.executable).parent))
    assert exe is not None
    db = get_settings().resolved_db_path()
    record(db, "fresh", OperationKind.T2I, NB3, outputs=2)
    env = {**os.environ, "GFLOW_CLI_DB_PATH": str(db)}

    result = subprocess.run(
        [exe, "data", "usage", "--json"],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        env=env,
        check=True,
    )
    payload = json.loads(result.stdout)
    assert [(w["pool"], w["images"]) for w in payload["windows"]] == [("Nano Banana 3", 2)]

    listing = subprocess.run(
        [exe, "data", "list", "images", "--json"],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        env=env,
        check=True,
    )
    # The seeded asset rows hold no model; the listing takes the operation's (#2000).
    assert {json.loads(line)["model"] for line in listing.stdout.splitlines()} == {NB3}

    params = StdioServerParameters(command=exe, args=["mcp", "run"], env=env)
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            reply = await session.call_tool("gflow_image_usage", {})
    assert not reply.is_error
    assert json.loads(getattr(reply.content[0], "text")) == payload  # noqa: B009
