"""Opt-in live Flow Music generation through the installed CLI and MCP (#1539, #2376).

Spends 5 Flow Music credits (60 tokens) per test and needs a profile already signed in via
`gflow auth login --music`. The cost is an account-wide balance difference: run the tests one at a
time, with nothing else spending on the account:

    GFLOW_CLI_E2E_RUN_AUDIO=1 GFLOW_CLI_E2E_FLOW_MUSIC_PROFILE=<name> pytest -m e2e_audio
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

from tests.e2e.conftest import InstalledGFlow, _restore_real_home

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.e2e_audio,
    pytest.mark.skipif(
        os.environ.get("GFLOW_CLI_E2E_RUN_AUDIO") != "1"
        or not os.environ.get("GFLOW_CLI_E2E_FLOW_MUSIC_PROFILE"),
        reason=(
            "spends Flow Music credits: set GFLOW_CLI_E2E_RUN_AUDIO=1 and "
            "GFLOW_CLI_E2E_FLOW_MUSIC_PROFILE"
        ),
    ),
]


@pytest.fixture
def music_case(installed_gflow: InstalledGFlow, tmp_path: Path) -> dict[str, Any]:
    assert shutil.which("ffprobe"), "ffprobe is required to measure delivered duration"
    plan = tmp_path / "plan.toml"
    plan.write_text(
        'out = "sounds"\n'
        '[[sounds]]\nid = "calm-cue"\n'
        'prompt = "calm ambient felt piano, soft warm pads, slow tempo"\n'
        'seconds = 60.0\nsource = "flow-music"\n',
        encoding="utf-8",
    )
    env = dict(os.environ)
    _restore_real_home(env)
    env.pop("GFLOW_MCP_NO_SPEND", None)
    env["GFLOW_CLI_OUTPUT_DIR"] = str(tmp_path)
    return {
        "gflow": str(installed_gflow.gflow),
        "env": env,
        "root": tmp_path,
        "plan": plan,
        "profile": os.environ["GFLOW_CLI_E2E_FLOW_MUSIC_PROFILE"],
    }


def _assert_delivered(root: Path, report: dict[str, Any]) -> None:
    [sound] = report["sounds"]
    assert sound["status"] == "made", report
    assert sound["source"] == "flow-music"
    assert sound["public_url"] and sound["public_url"].startswith("https://")
    if sound["cost"] is None:  # measured 2026-12-31: two of 37 songs were never debited
        assert report["spent_is_lower_bound"] is True and report["spent"] == 0
    else:
        assert sound["cost"] == {"amount": 5, "unit": "credits"}
        assert report["spent_is_lower_bound"] is False and report["spent"] == 5
    delivered = _probe(root / "sounds" / "calm-cue.mp3")
    assert delivered["format_name"] == "mp3"
    assert abs(float(delivered["duration"]) - 60.0) <= 0.25
    # Never short of the request, or its opening is looped; the older audio__create_song made 172 s.
    assert 60 <= float(_probe(sound["public_url"])["duration"]) < 90
    if sound["cost"] is None:  # not a pass: a broken balance read looks the same
        pytest.xfail("no debit seen in time: compare the account's balance")


def _probe(source: str | Path) -> dict[str, Any]:
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,format_name",
            "-of",
            "json",
            source,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return json.loads(probe.stdout)["format"]


def test_cli_generates_and_trims_a_flow_music_cue(music_case: dict[str, Any]) -> None:
    result = subprocess.run(
        [
            music_case["gflow"],
            "audio",
            "generate",
            str(music_case["plan"]),
            "--profile",
            music_case["profile"],
            "--allow-public-clips",
            "--max-credits",
            "5",
            "--json",
        ],
        env=music_case["env"],
        capture_output=True,
        text=True,
        timeout=480,
    )
    assert result.returncode == 0, result.stderr
    _assert_delivered(music_case["root"], json.loads(result.stdout))


def test_mcp_tool_generates_and_trims_a_flow_music_cue(music_case: dict[str, Any]) -> None:
    params = StdioServerParameters(
        command=music_case["gflow"], args=["mcp", "run"], env=music_case["env"]
    )

    async def call() -> dict[str, Any]:
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.call_tool(
                    "gflow_generate_audio",
                    {
                        "plan": "plan.toml",
                        "profile": music_case["profile"],
                        "allow_public_clips": True,
                        "max_credits": 5,
                    },
                )
                assert not result.is_error, result
                return json.loads(result.content[0].text)

    report = asyncio.run(asyncio.wait_for(call(), timeout=480))
    assert report["status"] == "ok", report
    _assert_delivered(music_case["root"], report)
