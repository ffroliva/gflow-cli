"""`gflow mcp run` when the host application drops one of its pipes.

Real subprocesses: the failures were OS errors from the pipes themselves, which a
stand-in stream would only assume.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from gflow_cli import cli
from gflow_cli.update_check import UpdateNotice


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


def _start(home: Path, *args: str, stderr: int) -> subprocess.Popen[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GFLOW_CLI_")}
    env |= {"GFLOW_CLI_HOME": str(home), "GFLOW_CLI_TELEMETRY": "off", "PYTHONUTF8": "1"}
    return subprocess.Popen(
        [sys.executable, "-m", "gflow_cli", "mcp", "run", *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=stderr,
        env=env,
        cwd=home,
        text=True,
    )


def test_a_client_that_stops_reading_ends_the_server_cleanly(tmp_path: Path) -> None:
    log = tmp_path / "stderr.log"
    with log.open("w", encoding="utf-8") as stderr:
        proc = _start(tmp_path, stderr=stderr.fileno())
        assert proc.stdin and proc.stdout
        proc.stdin.write(_INITIALIZE + "\n")
        proc.stdin.flush()
        assert '"result"' in proc.stdout.readline()
        proc.stdout.close()
        proc.stdin.write(_line(2, "tools/list", {}) + "\n")
        proc.stdin.close()
        code = proc.wait(timeout=60)
    text = log.read_text(encoding="utf-8", errors="replace")
    assert (code, "Traceback" in text) == (0, False), text[-2000:]


@pytest.mark.parametrize("args", [("--profile", "main"), ("--no-spend",)])
def test_a_dead_stderr_does_not_stop_a_server_with_a_start_up_note(
    tmp_path: Path, args: tuple[str, ...]
) -> None:
    read_end, write_end = os.pipe()
    os.close(read_end)
    proc = _start(tmp_path, *args, stderr=write_end)
    os.close(write_end)
    out, _ = proc.communicate(_INITIALIZE + "\n", timeout=60)
    assert '"result"' in out
    assert proc.returncode == 0


class _DeadStream:
    encoding = "utf-8"

    def write(self, _text: str) -> int:
        raise OSError(22, "Invalid argument")

    def flush(self) -> None:
        raise OSError(22, "Invalid argument")

    def isatty(self) -> bool:
        return False


def test_a_dead_stderr_does_not_stop_a_command_that_has_an_update_notice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "stderr", _DeadStream())
    notice = UpdateNotice(installed="0.1.0", latest="9.9.9")

    cli._note_on_stderr(lambda: cli._print_update_notice(notice))

    sys.stderr.write("later writes go nowhere, quietly")
    sys.stderr.flush()
