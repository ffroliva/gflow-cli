"""Live `gflow audio generate` against ElevenLabs, through the installed CLI and MCP (#1797).

Opt-in: it spends provider credits (about 20 ElevenLabs credits per test) and needs a key.

    GFLOW_CLI_E2E_RUN_AUDIO=1 ELEVENLABS_API_KEY=... pytest -m e2e_audio

No Flow profile, browser or Flow credit is involved.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tests.e2e.conftest import InstalledGFlow
from tests.e2e.test_telemetry_local_e2e import clean_home as _clean_home_fixture  # noqa: F401

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.e2e_audio,
    pytest.mark.skipif(
        os.environ.get("GFLOW_CLI_E2E_RUN_AUDIO") != "1"
        or not os.environ.get("ELEVENLABS_API_KEY"),
        reason="spends ElevenLabs credits: set GFLOW_CLI_E2E_RUN_AUDIO=1 and ELEVENLABS_API_KEY",
    ),
]

_SECONDS = 2.0


@pytest.fixture
def audio_case(request: pytest.FixtureRequest, tmp_path: Path) -> dict[str, Any]:
    installed = request.getfixturevalue("installed_gflow")
    _, env = request.getfixturevalue("_clean_home_fixture")
    assert isinstance(installed, InstalledGFlow)
    assert shutil.which("ffprobe"), "ffprobe is required, and is checked before the paid request"
    env.pop("GFLOW_MCP_NO_SPEND", None)  # an explicit paid opt-in; no-spend would hide the tool
    env["GFLOW_CLI_OUTPUT_DIR"] = str(tmp_path)
    plan = tmp_path / "plan.toml"
    plan.write_text(
        'out = "sounds"\n[[sounds]]\nid = "knock"\n'
        f'prompt = "three firm knocks on a wooden door"\nseconds = {_SECONDS}\ninfluence = 0.3\n',
        encoding="utf-8",
    )
    return {"installed": installed, "env": env, "root": tmp_path, "plan": plan}


def _assert_delivered(root: Path, report: dict[str, Any]) -> None:
    [sound] = report["sounds"]
    assert sound["status"] == "made", report
    assert sound["cost"]["unit"] == "credits"
    assert sound["cost"]["amount"] > 0  # the reply's character-cost header
    assert report["spent"] == sound["cost"]["amount"]
    mp3 = root / "sounds" / "knock.mp3"
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,format_name",
            "-of",
            "json",
            mp3,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    fmt = json.loads(probe.stdout)["format"]
    assert fmt["format_name"] == "mp3"
    assert abs(float(fmt["duration"]) - _SECONDS) <= 0.1
    manifest = json.loads((root / "sounds" / "manifest.json").read_text(encoding="utf-8"))
    record = manifest["sounds"]["knock"]
    assert record["status"] == "made"
    assert record["source"] == "elevenlabs"
    assert record["requested_seconds"] == _SECONDS
    assert record["cost"] == sound["cost"]


def test_the_installed_cli_generates_a_two_second_sound(audio_case: dict[str, Any]) -> None:
    installed: InstalledGFlow = audio_case["installed"]
    result = subprocess.run(
        [str(installed.gflow), "audio", "generate", str(audio_case["plan"]), "--json"],
        capture_output=True,
        text=True,
        env=audio_case["env"],
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    assert "knock.mp3" in result.stderr  # progress goes to stderr, stdout stays JSON
    _assert_delivered(audio_case["root"], json.loads(result.stdout))
    assert os.environ["ELEVENLABS_API_KEY"] not in result.stdout + result.stderr


def test_the_installed_mcp_tool_generates_a_two_second_sound(audio_case: dict[str, Any]) -> None:
    installed: InstalledGFlow = audio_case["installed"]
    params = StdioServerParameters(
        command=str(installed.gflow), args=["mcp", "run"], env=audio_case["env"]
    )

    async def call() -> dict[str, Any]:
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.call_tool("gflow_generate_audio", {"plan": "plan.toml"})
                assert not result.is_error, result
                return json.loads(result.content[0].text)

    report = asyncio.run(call())
    assert report["status"] == "ok", report
    _assert_delivered(audio_case["root"], report)
