"""The SEP-2663 task reply through a real stdio server and the official MCP client (#1105).

No account and no credits: the profile is signed out, so its job cannot reach Flow's generator.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import MCPError
from mcp.types import METHOD_NOT_FOUND, MISSING_REQUIRED_CLIENT_CAPABILITY
from pydantic import TypeAdapter

from tests.e2e.test_mcp_tool_refusal_e2e import MAKE_PROFILE, SRC
from tests.mcp.test_tasks_extension import _CreateTaskPayload, _Raw, _TasksClientExtension

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]


async def _task_call(client: Client, method: str, task_id: str) -> dict[str, Any]:
    session = client._session  # pyright: ignore[reportPrivateUsage]
    assert session is not None
    params: dict[str, Any] = {"taskId": task_id}
    if method == "tasks/update":
        params["inputResponses"] = {}
    return await session.send_request(
        _Raw(method=method, params=params), TypeAdapter(dict[str, Any])
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("declares", [True, False])
async def test_a_background_job_is_a_task_only_for_a_client_that_declares_tasks(
    declares: bool, tmp_path: Path
) -> None:
    env = {
        "GFLOW_CLI_HOME": str(tmp_path / "home"),
        "GFLOW_CLI_TELEMETRY": "0",
        "GFLOW_CLI_UPDATE_CHECK": "0",
        "GFLOW_CLI_BROWSER_VISIBILITY": "headless",
        "PYTHONUTF8": "1",
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "GFLOW_CLI_OUTPUT_DIR": str(tmp_path),
        "PYTHONPATH": str(SRC),
    }
    subprocess.run([sys.executable, "-c", MAKE_PROFILE], env=env, check=True, timeout=60)
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "gflow_cli", "mcp", "run"], env=env
    )
    seen: list[_CreateTaskPayload] = []
    extensions = [_TasksClientExtension(seen)] if declares else None

    async with Client(stdio_client(server), mode="2026-07-28", extensions=extensions) as client:
        reply = await client.call_tool(
            "gflow_generate_image", {"prompt": "a red kite", "profile": "probe", "wait": False}
        )
        assert not reply.is_error, reply
        assert reply.structured_content is not None
        task_id = reply.structured_content["task_id"]
        with pytest.raises(MCPError) as update:
            await _task_call(client, "tasks/update", task_id)
        assert update.value.code == (
            METHOD_NOT_FOUND if declares else MISSING_REQUIRED_CLIENT_CAPABILITY
        )
        if not declares:
            assert seen == []
            with pytest.raises(MCPError) as refused:
                await _task_call(client, "tasks/get", task_id)
            assert refused.value.code == MISSING_REQUIRED_CLIENT_CAPABILITY
            return
        assert [task.task_id for task in seen] == [task_id]
        got = await _task_call(client, "tasks/get", task_id)
        assert got["status"] == "working" or got["result"]["isError"] is True  # signed out
        await _task_call(client, "tasks/cancel", task_id)
        ended = await _task_call(client, "tasks/get", task_id)
        assert ended["status"] in ("cancelled", "completed")
