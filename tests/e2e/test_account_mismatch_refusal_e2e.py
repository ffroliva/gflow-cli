"""A profile marked by a failed ``gflow auth login --account`` is refused on both doors (#773).

The marker is written into the real e2e profile, so the run proves that a profile whose
saved session Flow would otherwise accept is refused before anything reads it: the CLI
in a fresh process (exit 38), and the MCP twin an agent calls (an exit-38 problem).
The refusal comes before any cookie read, browser launch or request, so this costs
nothing. The marker is removed in teardown, whatever the outcome.

Opt-in: ``-m e2e_auth`` with ``GFLOW_CLI_E2E_PROFILE`` set.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.profile_store import ACCOUNT_MISMATCH_FILE

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

_REQUIRED = "e2e-required@example.com"


@pytest.fixture
def marked_profile(e2e_profile_dir: Path) -> Iterator[Path]:
    marker = e2e_profile_dir / ACCOUNT_MISMATCH_FILE
    assert not marker.exists(), f"{marker} already exists; refusing to touch it"
    marker.write_text(f"{_REQUIRED}\n", encoding="utf-8")
    try:
        yield e2e_profile_dir
    finally:
        marker.unlink(missing_ok=True)


def test_cli_refuses_a_marked_profile_with_exit_38(marked_profile: Path) -> None:
    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    env = {**os.environ, "PYTHONUTF8": "1", "GFLOW_CLI_HOME": str(marked_profile.parent)}
    result = subprocess.run(
        [sys.executable, "-m", "gflow_cli", "credits", "user", "--profile", profile],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=120,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 38, output
    assert f"gflow auth login --profile {profile} --account {_REQUIRED}" in output


async def test_mcp_refuses_a_marked_profile_with_exit_38(marked_profile: Path) -> None:
    from gflow_cli.mcp import tools

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    result: dict[str, Any] = await tools.gflow_get_credits(profile=profile)
    assert result.get("status") == "error", result
    # The type is the exit-38 class's (EXIT_CODE_MAP[FlowAccountChooserError] == 38).
    assert result["error"]["type"].endswith("/flow-account-chooser"), result
    assert _REQUIRED in result["error"]["remediation_hint"], result
