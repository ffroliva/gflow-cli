"""Opt-in live `gflow audio generate` against Google Flow Music (#1539).

Spends 5 Flow Music credits (60 tokens) per run and needs a profile already signed in via
`gflow auth login --music`:

    GFLOW_CLI_E2E_RUN_AUDIO=1 GFLOW_CLI_E2E_FLOW_MUSIC_PROFILE=<name> pytest -m e2e_audio
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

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


def test_cli_generates_and_trims_a_flow_music_cue(
    installed_gflow: InstalledGFlow, tmp_path: Path
) -> None:
    assert shutil.which("ffprobe"), "ffprobe is required to measure delivered duration"
    profile = os.environ["GFLOW_CLI_E2E_FLOW_MUSIC_PROFILE"]
    plan = tmp_path / "plan.toml"
    plan.write_text(
        'out = "sounds"\n'
        '[[sounds]]\nid = "calm-cue"\n'
        'prompt = "calm ambient felt piano, soft warm pads, slow tempo"\n'
        'seconds = 15.0\nsource = "flow-music"\n',
        encoding="utf-8",
    )
    child_env = dict(os.environ)
    _restore_real_home(child_env)
    result = subprocess.run(
        [
            str(installed_gflow.gflow),
            "audio",
            "generate",
            str(plan),
            "--profile",
            profile,
            "--allow-public-clips",
            "--max-credits",
            "5",
            "--json",
        ],
        env=child_env,
        capture_output=True,
        text=True,
        timeout=480,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    [sound] = report["sounds"]
    assert sound["status"] == "made"
    assert sound["source"] == "flow-music"
    assert sound["public_url"] and sound["public_url"].startswith("https://")
    mp3 = tmp_path / "sounds" / "calm-cue.mp3"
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
    assert abs(float(fmt["duration"]) - 15.0) <= 0.25
