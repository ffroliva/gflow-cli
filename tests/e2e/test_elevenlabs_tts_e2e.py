"""Live `gflow voice tts --provider elevenlabs`, through the installed CLI and MCP (#2103).

Opt-in: it spends ElevenLabs credits (about 20 per test).

    GFLOW_CLI_E2E_RUN_AUDIO=1 ELEVENLABS_API_KEY=... GFLOW_CLI_E2E_ELEVENLABS_VOICE=<voice id> \
        pytest -m e2e_audio tests/e2e/test_elevenlabs_tts_e2e.py

No Flow profile, browser or Flow credit is involved.
"""

from __future__ import annotations

import asyncio
import json
import os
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
        or not os.environ.get("ELEVENLABS_API_KEY")
        or not os.environ.get("GFLOW_CLI_E2E_ELEVENLABS_VOICE"),
        reason="spends ElevenLabs credits: set GFLOW_CLI_E2E_RUN_AUDIO=1, ELEVENLABS_API_KEY "
        "and GFLOW_CLI_E2E_ELEVENLABS_VOICE",
    ),
]

_TEXT = "A short live check."


@pytest.fixture
def tts_case(request: pytest.FixtureRequest, tmp_path: Path) -> dict[str, Any]:
    installed = request.getfixturevalue("installed_gflow")
    _, env = request.getfixturevalue("_clean_home_fixture")
    assert isinstance(installed, InstalledGFlow)
    env.pop("GFLOW_MCP_NO_SPEND", None)  # an explicit paid opt-in
    env["GFLOW_CLI_OUTPUT_DIR"] = str(tmp_path)
    voice = os.environ["GFLOW_CLI_E2E_ELEVENLABS_VOICE"]
    return {"installed": installed, "env": env, "root": tmp_path, "voice": voice}


def _assert_delivered(out_file: Path, report: dict[str, Any]) -> None:
    assert report["status"] == "ok", report
    assert report["media_type"].startswith("audio/")
    assert report["expected_cost"] == len(_TEXT)
    assert report["cost"] is not None and report["cost"] > 0  # the character-cost header
    assert report["cost_unit"] == "credits"
    assert out_file.stat().st_size > 1000


def test_the_installed_cli_narrates_with_elevenlabs(tts_case: dict[str, Any]) -> None:
    installed: InstalledGFlow = tts_case["installed"]
    install = subprocess.run(
        ["uv", "pip", "install", "--python", str(installed.python), "av>=12"],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert install.returncode == 0, install.stderr
    out_file = tts_case["root"] / "cli.mp3"
    result = subprocess.run(
        [
            str(installed.gflow),
            "voice",
            "tts",
            _TEXT,
            "--provider",
            "elevenlabs",
            "--voice",
            tts_case["voice"],
            "--max-credits",
            str(len(_TEXT)),
            "--out-file",
            str(out_file),
            "--timings",
            "--json",
        ],
        capture_output=True,
        text=True,
        env=tts_case["env"],
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    _assert_delivered(out_file, report)
    doc = json.loads(Path(report["timings_path"]).read_text(encoding="utf-8"))
    assert (doc["schema"], doc["provider"], doc["source"]) == ("words/1", "elevenlabs", "native")
    assert [word["text"] for word in doc["words"]] == _TEXT.split()
    assert doc["audio"]["duration_ms"] > 0
    assert os.environ["ELEVENLABS_API_KEY"] not in result.stdout + result.stderr


def test_the_installed_mcp_tool_narrates_with_elevenlabs(tts_case: dict[str, Any]) -> None:
    installed: InstalledGFlow = tts_case["installed"]
    params = StdioServerParameters(
        command=str(installed.gflow), args=["mcp", "run"], env=tts_case["env"]
    )
    arguments = {
        "text": _TEXT,
        "out_file": "mcp.mp3",
        "provider": "elevenlabs",
        "voice": tts_case["voice"],
        "max_credits": len(_TEXT),
    }

    async def call() -> dict[str, Any]:
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.call_tool("gflow_voice_tts", arguments)
                assert not result.is_error, result
                return json.loads(result.content[0].text)

    _assert_delivered(tts_case["root"] / "mcp.mp3", asyncio.run(call()))
