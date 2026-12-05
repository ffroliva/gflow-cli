"""``gflow feedback`` and ``gflow_feedback`` against an installed wheel (#1803).

The installed package's own ``IncidentRecorder`` stages a bundle from a failure whose text
holds secrets; the installed CLI and MCP server then draft the issue from it. No browser,
no Flow account, no credits, no network.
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
SECRETS = (
    "ya29.AbC123secretToken",
    "SAPISID=xyzCookieValue",
    "alice@example.com",
    "C:\\Users\\alice\\clip.png",
    "/home/bob/clip.png",
    PROMPT,
    PROJECT_ID,
    "CAMaJDk5ZmMtbWVkaWEtaWQ",
    "@Maria",
)
PROBES = (*SECRETS, "alice", "bob", "Maria", "fox")

# Runs inside the installed venv, so the bundle is written by the shipped recorder.
STAGE = """
import asyncio, sys
import structlog
from gflow_cli import diagnostics, telemetry
from gflow_cli.cli import main
from gflow_cli.config import Settings
from gflow_cli.diagnostics import IncidentRecorder
from gflow_cli.errors import UiSelectorDriftError

home, secrets, argv = sys.argv[1], sys.argv[2], sys.argv[3:]

async def stage():
    diagnostics.CLI_FLAGS.set(tuple(telemetry.leaf_and_flags(main, argv)[1]))
    structlog.contextvars.bind_contextvars(cli_command="video t2v")
    rec = IncidentRecorder(Settings(home=home))
    telemetry.note_host("migrated")
    try:
        raise UiSelectorDriftError(secrets) from RuntimeError(secrets)
    except UiSelectorDriftError as exc:
        await rec.capture_failure(exc, page=None, phase="video_generation")
    await rec.finalize_all(close_ok=True)

asyncio.run(stage())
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
    argv = ["video", "t2v", PROMPT, "--project", PROJECT_ID, "--json"]
    staged = subprocess.run(
        [str(sandbox.installed.python), "-c", STAGE, str(sandbox.home), " ".join(SECRETS), *argv],
        env=sandbox.env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    assert staged.returncode == 0, staged.stderr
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
    assert doc["title"] == "video t2v: UiSelectorDriftError (exit 23)"
    assert "`video t2v` with flags `--project`, `--json`" in doc["body"]
    assert "Flow host: flow" in doc["body"]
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
