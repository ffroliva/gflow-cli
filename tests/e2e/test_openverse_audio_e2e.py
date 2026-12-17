"""Live `gflow audio generate` from Openverse, through the installed CLI and MCP (#1797).

Free: no Flow account, no key, no credits. Needs the network and the anonymous Openverse
allowance (1,000 requests a day), and PyAV in the installed wheel's venv to trim the clip.
Opt-in like every e2e_audio test:

    GFLOW_CLI_E2E_RUN_AUDIO=1 pytest -m e2e_audio tests/e2e/test_openverse_audio_e2e.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import av
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.e2e.conftest import InstalledGFlow
from tests.e2e.test_telemetry_local_e2e import clean_home as _clean_home_fixture  # noqa: F401

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.e2e_audio,
    pytest.mark.skipif(
        os.environ.get("GFLOW_CLI_E2E_RUN_AUDIO") != "1",
        reason="live audio e2e: set GFLOW_CLI_E2E_RUN_AUDIO=1 (Openverse itself is free)",
    ),
]


@pytest.fixture
def openverse_case(request: pytest.FixtureRequest, tmp_path: Path) -> dict[str, Any]:
    """The installed wheel with PyAV, an isolated home, and a one-sound Openverse plan."""
    installed = request.getfixturevalue("installed_gflow")
    _, env = request.getfixturevalue("_clean_home_fixture")
    assert isinstance(installed, InstalledGFlow)
    result = subprocess.run(
        ["uv", "pip", "install", "--python", str(installed.python), "av>=12"],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, f"installing PyAV failed:\n{result.stderr}"
    env.pop("GFLOW_MCP_NO_SPEND", None)
    env["GFLOW_CLI_OUTPUT_DIR"] = str(tmp_path)
    plan = tmp_path / "plan.toml"
    plan.write_text(
        'out = "sounds"\n[[sounds]]\nid = "rain"\nprompt = "rain on a window"\n'
        'seconds = 3.0\nsource = "openverse"\n',
        encoding="utf-8",
    )
    return {"installed": installed, "env": env, "root": tmp_path, "plan": plan}


def _assert_delivered(root: Path, report: dict[str, Any]) -> None:
    [sound] = report["sounds"]
    assert sound["status"] == "made", report
    assert sound["source"] == "openverse"
    assert sound["licence"].startswith(("CC0", "CC BY"))
    assert "None" not in sound["licence"]
    assert sound["public_url"].startswith("https://")
    assert sound["cost"] == {"amount": 0, "unit": "credits"}
    with av.open(str(root / "sounds" / "rain.mp3")) as container:
        assert container.duration is not None
        assert abs(container.duration / 1_000_000 - sound["delivered_seconds"]) <= 0.25
    manifest = json.loads((root / "sounds" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sounds"]["rain"]["licence"] == sound["licence"]


def test_cli_fetches_a_credited_library_sound_trimmed_to_the_requested_length(
    openverse_case: dict[str, Any],
) -> None:
    installed: InstalledGFlow = openverse_case["installed"]
    result = subprocess.run(
        [
            str(installed.gflow),
            "audio",
            "generate",
            str(openverse_case["plan"]),
            "--max-credits",
            "0",
            "--json",
        ],
        env=openverse_case["env"],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    _assert_delivered(openverse_case["root"], json.loads(result.stdout))


def test_mcp_tool_fetches_a_credited_library_sound(openverse_case: dict[str, Any]) -> None:
    installed: InstalledGFlow = openverse_case["installed"]
    params = StdioServerParameters(
        command=str(installed.gflow), args=["mcp", "run"], env=openverse_case["env"]
    )

    async def call() -> dict[str, Any]:
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.call_tool(
                    "gflow_generate_audio", {"plan": "plan.toml", "max_credits": 0}
                )
                assert not result.is_error, result
                return json.loads(result.content[0].text)

    report = asyncio.run(call())
    assert report["status"] == "ok", report
    _assert_delivered(openverse_case["root"], report)
