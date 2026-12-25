"""``gflow logs clean`` against an installed wheel. No browser, no Flow account, no network."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.e2e.conftest import InstalledGFlow

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_config]

SECRET = "FAKEVALUE0123456789abcdef"  # noqa: S105  # made up


def test_the_installed_command_finds_then_removes(
    installed_gflow: InstalledGFlow, tmp_path: Path
) -> None:
    log = tmp_path / "run.log"
    log.write_text(f"lost\n  - cookie: SID={SECRET}\nkept\n", encoding="utf-8")
    env = {**os.environ, "GFLOW_CLI_HOME": str(tmp_path / "home"), "GFLOW_CLI_TELEMETRY": "0"}

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        command = [str(installed_gflow.gflow), "logs", "clean", "--file", str(log), "--json", *args]
        return subprocess.run(
            command, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120
        )

    found = run()
    assert found.returncode == 33, found.stderr
    assert json.loads(found.stdout)["files"][0]["values"] == 1
    assert SECRET not in found.stdout + found.stderr
    cleaned = run("--yes")
    assert cleaned.returncode == 0, cleaned.stderr
    assert SECRET not in log.read_text(encoding="utf-8")
    assert log.read_text(encoding="utf-8").endswith("kept\n")
