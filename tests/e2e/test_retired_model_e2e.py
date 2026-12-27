"""#2068: a model Flow has retired is refused before anything is sent, on both doors.

Zero credits and no browser: gflow refuses from its own table, so nothing reaches Flow. The CLI
exits 11 with ``charged: no``; the MCP reply fails naming the same replacement.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from gflow_cli.mcp import image_tools
from gflow_cli.mcp.tools import gflow_generate_video
from tests.e2e.conftest import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

_PROMPT = "a paper boat on a still pond"
_VIDEO = [
    ("omni-flash", "omni-1.2-flash"),
    ("veo-fast", "veo-lite"),
    ("veo-quality", "veo-lite"),
]
_IMAGE = [("nano-pro", "nano3"), ("image4", "nano2")]


@pytest.mark.parametrize(
    ("command", "model", "replacement"),
    [(["video", "t2v"], *row) for row in _VIDEO] + [(["image", "t2i"], *row) for row in _IMAGE],
)
def test_e2e_cli_refuses_a_retired_model(
    e2e_env: RedactedEnv, command: list[str], model: str, replacement: str
) -> None:
    proc = subprocess.run(  # noqa: S603 - fixed argv, our own CLI
        [sys.executable, "-m", "gflow_cli", *command, _PROMPT, "--model", model, "--json"],
        env=e2e_env.copy(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=120,
    )

    assert proc.returncode == 11, proc.stdout[-800:] + proc.stderr[-800:]
    reply = json.loads(proc.stdout)
    assert "was retired by Flow" in proc.stdout and replacement in proc.stdout, reply
    assert '"charged": "no"' in json.dumps(reply), reply


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "replacement"), _VIDEO)
async def test_e2e_mcp_refuses_a_retired_video_model(
    e2e_env: RedactedEnv, e2e_profile_dir: object, model: str, replacement: str
) -> None:
    del e2e_profile_dir  # selects the real authenticated gflow home
    result = await gflow_generate_video(
        prompt=_PROMPT, model=model, profile=e2e_env["GFLOW_CLI_PROFILE"], wait=True
    )
    assert result["status"] == "failed", result
    assert "was retired by Flow" in str(result) and replacement in str(result), result


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "replacement"), _IMAGE)
async def test_e2e_mcp_refuses_a_retired_image_model(
    e2e_env: RedactedEnv, e2e_profile_dir: object, model: str, replacement: str
) -> None:
    del e2e_profile_dir
    result = await image_tools.gflow_generate_image(
        prompt=_PROMPT, model=model, profile=e2e_env["GFLOW_CLI_PROFILE"], wait=True
    )
    assert result["status"] == "failed", result
    assert "was retired by Flow" in str(result) and replacement in str(result), result
