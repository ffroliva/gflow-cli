"""`gflow mcp run` when the host application drops one of its pipes.

Real subprocesses: the failures were OS errors from the pipes themselves, which a
stand-in stream would only assume.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


def _line(message_id: int, method: str, params: dict[str, object]) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": message_id, "method": method, "params": params})


_INITIALIZE = _line(
    1,
    "initialize",
    {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    },
)

_GFLOW = ("-m", "gflow_cli")
# A source checkout never shows the update notice on its own.
_GFLOW_WITH_UPDATE_NOTICE = (
    "-c",
    "import gflow_cli.cli as cli; from gflow_cli.update_check import UpdateNotice;"
    "cli.maybe_notify_update = lambda: UpdateNotice(installed='0.1.0', latest='9.9.9');"
    "cli.main()",
)


def _start(
    home: Path,
    *args: str,
    stderr: int,
    env: dict[str, str] | None = None,
    program: tuple[str, ...] = _GFLOW,
) -> subprocess.Popen[str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("GFLOW_CLI_")}
    base |= {"GFLOW_CLI_HOME": str(home), "GFLOW_CLI_TELEMETRY": "off", "PYTHONUTF8": "1"}
    return subprocess.Popen(
        [sys.executable, *program, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=stderr,
        env=base | (env or {}),
        cwd=home,
        text=True,
    )


def _initialize(proc: subprocess.Popen[str]) -> None:
    assert proc.stdin and proc.stdout
    proc.stdin.write(_INITIALIZE + "\n")
    proc.stdin.flush()
    # A server that stays up without replying must fail the test, not hang it.
    deadline = threading.Timer(60, proc.kill)
    deadline.start()
    try:
        assert '"result"' in proc.stdout.readline()
    finally:
        deadline.cancel()


def _stop_reading_and_wait(proc: subprocess.Popen[str]) -> int:
    """Close the reply pipe, then make the server answer into it."""
    assert proc.stdin and proc.stdout
    proc.stdout.close()
    proc.stdin.write(_line(2, "tools/list", {}) + "\n")
    proc.stdin.flush()
    # End of input cancels a reply not yet written: give the server time to write it.
    time.sleep(1)
    proc.stdin.close()
    return proc.wait(timeout=60)


def test_a_client_that_stops_reading_ends_the_server_cleanly(tmp_path: Path) -> None:
    log = tmp_path / "stderr.log"
    with log.open("w", encoding="utf-8") as stderr:
        proc = _start(
            tmp_path,
            *("mcp", "run", "--profile", "main"),
            stderr=stderr.fileno(),
            env={"GFLOW_CLI_LOG_LEVEL": "INFO"},
        )
        _initialize(proc)
        code = _stop_reading_and_wait(proc)
    text = log.read_text(encoding="utf-8", errors="replace")
    assert (code, "Traceback" in text) == (0, False), text[-2000:]
    # A healthy host keeps receiving the start-up note and the log.
    assert "MCP server using profile: main" in text
    assert "mcp.server.starting" in text


@pytest.mark.parametrize(
    ("args", "env", "program"),
    [
        (("mcp", "run", "--profile", "main"), {}, _GFLOW),
        (("mcp", "run", "--profile", "main"), {"GFLOW_CLI_LOG_LEVEL": "INFO"}, _GFLOW),
        (("mcp", "run", "--no-spend"), {}, _GFLOW),
        (("-v", "mcp", "run", "--no-spend"), {}, _GFLOW),
        (("mcp", "run"), {"GFLOW_CLI_GEMINI_API_KEY": "x"}, _GFLOW),
        (("mcp", "run"), {}, _GFLOW_WITH_UPDATE_NOTICE),
    ],
    ids=["profile", "profile-info", "no-spend", "verbose", "removed-key", "update-notice"],
)
def test_a_dead_stderr_does_not_stop_the_server(
    tmp_path: Path, args: tuple[str, ...], env: dict[str, str], program: tuple[str, ...]
) -> None:
    read_end, write_end = os.pipe()
    os.close(read_end)
    proc = _start(tmp_path, *args, stderr=write_end, env=env, program=program)
    os.close(write_end)
    _initialize(proc)
    assert proc.stdin
    proc.stdin.close()
    assert proc.wait(timeout=60) == 0


def test_a_host_that_closes_both_pipes_ends_the_server_cleanly(tmp_path: Path) -> None:
    proc = _start(
        tmp_path,
        *("mcp", "run"),
        stderr=subprocess.PIPE,
        env={"GFLOW_CLI_LOG_LEVEL": "INFO"},
    )
    _initialize(proc)
    assert proc.stderr
    proc.stderr.close()
    assert _stop_reading_and_wait(proc) == 0
