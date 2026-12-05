"""``gflow feedback`` and ``gflow_feedback`` against an installed wheel (#1803).

A real command fails offline: ``gflow image t2i`` meets a profile another process holds,
so the installed CLI raises ``ProfileLockedError`` through ``run_with_handlers`` and its
own ``IncidentRecorder`` stages a bundle before any browser starts. Its detail names the
local profile path; the argv carries a prompt and a project id. The installed CLI and MCP
server then draft the issue from that bundle. No browser, no Flow account, no credits, no
network.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote_plus

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.e2e.conftest import InstalledGFlow

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_config]

PROMPT = "a red fox walking through deep snow at dawn"
PROJECT_ID = "9f0c1d2e-3b4a-4c5d-8e7f-001122334455"
PROBES = (PROMPT, PROJECT_ID, "fox", "profile_default")

# Runs inside the installed venv: holds the default profile's lease until stdin closes.
HOLD = """
import sys
from gflow_cli.auth import profile_dir
from gflow_cli.profile_lease import ProfileLease

path = profile_dir("default")
path.mkdir(parents=True, exist_ok=True)
lease = ProfileLease(path).acquire()
print("held", flush=True)
sys.stdin.read()
lease.release()
"""


@dataclass(frozen=True)
class Sandbox:
    installed: InstalledGFlow
    home: Path
    env: dict[str, str]

    def run(self, *args: str, expect: int = 0) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [str(self.installed.gflow), *args],
            cwd=self.home,
            env=self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        assert result.returncode == expect, f"{args} exited {result.returncode}:\n{result.stderr}"
        return result


@pytest.fixture
def sandbox(installed_gflow: InstalledGFlow, tmp_path: Path) -> Sandbox:
    home = tmp_path / "home"
    home.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("GFLOW", "FLOW_CLI_")) and k.upper() != "PYTHONPATH"
    }
    env.update(
        GFLOW_CLI_HOME=str(home),
        GFLOW_CLI_UPDATE_CHECK="0",
        GFLOW_CLI_TELEMETRY="0",
        PYTHONUTF8="1",
    )
    return Sandbox(installed_gflow, home, env)


def _stage(sandbox: Sandbox) -> None:
    holder = subprocess.Popen(
        [str(sandbox.installed.python), "-c", HOLD],
        env=sandbox.env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        failed = sandbox.run("image", "t2i", PROMPT, "--project", PROJECT_ID, "--json", expect=11)
    finally:
        holder.communicate(timeout=60)
    assert json.loads(failed.stdout)["error"]["class"] == "ProfileLockedError"
    assert list((sandbox.home / "incidents").glob("*/*/manifest.json")), "no bundle was staged"


def _assert_no_secret(text: str) -> None:
    for shown in (text, unquote_plus(text)):
        for probe in PROBES:
            assert probe not in shown, probe
            assert json.dumps(probe)[1:-1] not in shown, probe


def test_the_installed_cli_drafts_feedback_from_a_real_bundle(sandbox: Sandbox) -> None:
    _stage(sandbox)

    text = sandbox.run("feedback").stdout
    doc = json.loads(sandbox.run("feedback", "--json").stdout)

    _assert_no_secret(text)
    _assert_no_secret(json.dumps(doc))
    assert doc["status"] == "ok"
    assert doc["title"] == "image t2i: ProfileLockedError (exit 11)"
    assert "`image t2i` with flags `--project`, `--json`" in doc["body"]
    assert "Phase / route: profile_lease / -" in doc["body"]
    assert "(https://gflow-cli.dev/errors/profile-locked)" in doc["body"]
    assert "- Fingerprint: `ProfileLockedError" in doc["body"]
    assert "- Fingerprint: `unknown`" not in doc["body"]
    assert doc["url"].startswith(
        "https://github.com/ffroliva/gflow-cli/issues/new?template=bug_report.yml&title="
    )
    assert text.strip().splitlines()[-1] == doc["url"]


def test_the_installed_cli_refuses_without_a_bundle_or_with_an_unsafe_id(
    sandbox: Sandbox,
) -> None:
    missing = sandbox.run("feedback", expect=11)
    assert "GFLOW_CLI_INCIDENT_CAPTURE" in missing.stdout + missing.stderr

    sandbox.run("feedback", "../../.ssh", expect=2)


@pytest.mark.asyncio
async def test_the_installed_mcp_twin_returns_the_same_draft(sandbox: Sandbox) -> None:
    _stage(sandbox)
    cli = json.loads(sandbox.run("feedback", "--json").stdout)

    params = StdioServerParameters(
        command=str(sandbox.installed.gflow),
        args=["mcp", "run"],
        cwd=sandbox.home,
        env=sandbox.env,
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        await session.initialize()
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        result = await session.call_tool("gflow_feedback", {})

    assert set(tools["gflow_feedback"].input_schema["properties"]) == {"incident_id"}
    reply = json.loads(result.content[0].text)  # type: ignore[union-attr]
    _assert_no_secret(json.dumps(reply))
    assert reply == cli
