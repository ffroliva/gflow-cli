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
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from tests.data.test_image_usage import NB3, record

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_data]


@pytest.mark.asyncio
async def test_usage_through_console_script_and_mcp(tmp_path: Path) -> None:
    exe = shutil.which("gflow", path=str(Path(sys.executable).parent))
    assert exe is not None
    db = get_settings().resolved_db_path()
    record(db, "fresh", OperationKind.T2I, NB3, outputs=2)
    with DataStore.open(db) as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        row_id = recorder.record_character_started(
            profile_name="a",
            profile_dir=tmp_path / "a",
            project_id="p",
            entity_id="ent-1",
            name="Nora",
            source="prompts",
            model="NARWHAL",
        )
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-char-0", "wf-char-1"],
            primary_media_ids=["char-0", "char-1"],
            model="NARWHAL",
        )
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
    assert [(w["pool"], w["images"]) for w in payload["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 2),
        ("Nano Banana 3", 2),
    ]

    listing = subprocess.run(
        [exe, "data", "list", "images", "--json"],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        env=env,
        check=True,
    )
    # Seeded t2i rows inherit the operation's model; generated character assets store NARWHAL.
    assert {json.loads(line)["model"] for line in listing.stdout.splitlines()} == {NB3, "NARWHAL"}

    params = StdioServerParameters(command=exe, args=["mcp", "run"], env=env)
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            reply = await session.call_tool("gflow_image_usage", {})
    assert not reply.is_error
    assert json.loads(getattr(reply.content[0], "text")) == payload  # noqa: B009
