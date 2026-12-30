"""E2E for #1386: `gflow doctor --composer` and MCP `gflow_doctor_composer` name the same composer.

Doctor runs as a real subprocess, then the MCP tool in-process, one after the other so only
one Chrome holds the profile at a time. Both open the live project page and must report the
same known verdict; neither clicks anything, so the second read sees the page the first left.

Opt-in: ``-m e2e_auth`` with ``GFLOW_CLI_E2E_PROFILE`` and ``GFLOW_CLI_E2E_PROJECT``.
**Cost: zero.** Two project page loads in the profile's browser; nothing is generated.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

_KNOWN = {"classic", "direct_command", "agent_mode", "agent_panel", "agent_only"}


async def test_doctor_and_mcp_agree_on_the_served_composer(
    e2e_profile_dir: Path, record_property: Callable[[str, object], None]
) -> None:
    from gflow_cli.mcp import doctor_tools

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project:
        pytest.skip("GFLOW_CLI_E2E_PROJECT is not set")

    proc = subprocess.run(  # noqa: S603 - our own CLI, fixed arguments
        [sys.executable, "-m", "gflow_cli", "doctor", "--composer", project, "--profile", profile]
        + ["--json"],
        capture_output=True,
        text=True,
        timeout=240,
        env=RedactedEnv(os.environ),
        check=False,
    )
    assert proc.returncode in (0, 33), proc.stderr[-2000:]  # 33: unrelated local findings
    [check] = [c for c in json.loads(proc.stdout)["checks"] if c["check"] == "composer.served"]
    cli_verdict = check["summary"].split()[0].removeprefix("composer=")

    result: dict[str, Any] = await doctor_tools.gflow_doctor_composer(
        project=project, profile=profile
    )

    assert check["summary"].startswith("composer="), check
    assert cli_verdict in _KNOWN, check
    assert check["severity"] == ("pass" if cli_verdict == "classic" else "info")
    if cli_verdict == "direct_command":
        assert "GFLOW_CLI_AGENT_CENTRIC_COMPOSER=1" in check["remediation"]
    assert result == {"status": "ok", "project": project, "composer": cli_verdict}
    record_property("composer", cli_verdict)
