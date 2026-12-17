"""Live `gflow audio generate` from Openverse with the installed CLI (#1797).

Free: no Flow account, no key, no credits. Needs the network and the anonymous Openverse
allowance (1,000 requests a day), and a transcoder (PyAV or ffmpeg) to trim the clip:

    pytest -m e2e_audio tests/e2e/test_openverse_audio_e2e.py
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import av
import pytest

from tests.e2e.conftest import InstalledGFlow, _restore_real_home

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_audio]


@pytest.fixture
def installed_chain_gflow(installed_gflow: InstalledGFlow) -> InstalledGFlow:
    """Add PyAV, which trims the clip, to the installed wheel's venv."""
    result = subprocess.run(
        ["uv", "pip", "install", "--python", str(installed_gflow.python), "av>=12"],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, f"installing PyAV failed:\n{result.stderr}"
    return installed_gflow


def test_cli_fetches_a_credited_library_sound_trimmed_to_the_requested_length(
    installed_chain_gflow: InstalledGFlow, tmp_path: Path
) -> None:
    plan = tmp_path / "plan.toml"
    plan.write_text(
        'out = "sounds"\n[[sounds]]\nid = "rain"\nprompt = "rain on a window"\n'
        'seconds = 3.0\nsource = "openverse"\n',
        encoding="utf-8",
    )
    child_env = dict(os.environ)
    _restore_real_home(child_env)
    result = subprocess.run(
        [
            str(installed_chain_gflow.gflow),
            "audio",
            "generate",
            str(plan),
            "--max-credits",
            "0",
            "--json",
        ],
        env=child_env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    [sound] = json.loads(result.stdout)["sounds"]
    assert sound["status"] == "made"
    assert sound["source"] == "openverse"
    assert sound["licence"].startswith(("CC0", "CC BY"))
    assert sound["public_url"].startswith("https://")
    assert sound["cost"] == {"amount": 0, "unit": "credits"}
    with av.open(str(tmp_path / "sounds" / "rain.mp3")) as container:
        assert container.duration is not None
        assert abs(container.duration / 1_000_000 - sound["delivered_seconds"]) <= 0.25
