"""``gflow mcp setup`` against the real client CLIs, in a throwaway home (#2162).

Zero credits, no browser, no Google account. The client's own ``mcp get`` is the
judge: it proves the written entry is one the client can read back.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_config]


def _run(args: list[str], env: dict[str, str], cwd: Path) -> str:
    done = subprocess.run(
        args, env=env, cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=120
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


@pytest.mark.parametrize(("target", "client"), [("codex", "codex"), ("claude-code", "claude")])
def test_the_client_reads_the_entry_back(tmp_path: Path, target: str, client: str) -> None:
    cli = shutil.which(client)
    if not cli:
        pytest.skip(f"the {client} CLI is not installed")
    config = tmp_path / client
    config.mkdir()
    env = {
        **os.environ,
        "CODEX_HOME": str(config),
        "CLAUDE_CONFIG_DIR": str(config),
        "GFLOW_CLI_HOME": str(tmp_path / "gflow"),
        "PYTHONUTF8": "1",
    }
    setup = [sys.executable, "-m", "gflow_cli", "mcp", "setup", "--target", target]

    _run(setup, env, tmp_path)
    entry = _run([cli, "mcp", "get", "gflow"], env, tmp_path)

    assert "mcp run" in entry
    assert "Already configured" in _run(setup, env, tmp_path)
