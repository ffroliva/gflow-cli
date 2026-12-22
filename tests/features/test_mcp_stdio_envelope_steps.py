"""#2218: ``gflow mcp run`` serves enveloped requests on a connection opened with initialize.

Offline: the subprocess is the real stdio server, no Flow, no profile, no credits.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp.types import UNSUPPORTED_PROTOCOL_VERSION
from pytest_bdd import given, scenarios, then, when

scenarios("mcp_stdio_envelope.feature")

_VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
_ENVELOPE = {
    _VERSION_KEY: "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "bdd", "version": "0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
_TIMEOUT_S = 60


class _Server:
    """A real ``gflow mcp run`` on pipes, in a temp home and cwd, free of ``GFLOW_CLI_*`` env."""

    def __init__(self, home: Path) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GFLOW_CLI_")}
        self.stderr_log = home / "stderr.log"
        self._stderr = self.stderr_log.open("wb")
        self.proc = subprocess.Popen(
            [sys.executable, "-c", "from gflow_cli.cli import main; main()", "mcp", "run"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            cwd=home,  # gflow reads ./.env, so the repo's must not apply
            env={
                **env,
                "PYTHONUTF8": "1",
                "GFLOW_CLI_HOME": str(home),
                "GFLOW_CLI_UPDATE_CHECK": "0",  # no PyPI request from a test
            },
        )
        self._lines: queue.Queue[bytes] = queue.Queue()
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self._lines.put(line)
        self._lines.put(b"")  # end of output

    def call(self, message: dict[str, Any]) -> dict[str, Any]:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        self.proc.stdin.flush()
        try:
            line = self._lines.get(timeout=_TIMEOUT_S)
        except queue.Empty:
            pytest.fail(f"no reply in {_TIMEOUT_S}s; stderr: {self._stderr_tail()}")
        if not line:
            pytest.fail(f"server exited; stderr: {self._stderr_tail()}")
        return json.loads(line)

    def _stderr_tail(self) -> str:
        return self.stderr_log.read_text(encoding="utf-8", errors="replace")[-600:]

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self._reader.join(timeout=_TIMEOUT_S)
        if self.proc.stdout:
            self.proc.stdout.close()
        self._stderr.close()


def _initialize(server: _Server) -> None:
    reply = server.call(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "bdd", "version": "0"},
            },
        }
    )
    assert "result" in reply, reply


def _tools_list(meta: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": meta}}


@pytest.fixture
def server(tmp_path: Path) -> Iterator[_Server]:
    started = _Server(tmp_path)
    yield started
    started.close()


@pytest.fixture
def reply() -> dict[str, Any]:
    return {}


@given("a gflow MCP stdio server")
def _given_server(server: _Server) -> None:
    assert server.proc.poll() is None


@when("the client sends initialize and then tools/list carrying the protocol-version key")
def _when_enveloped_after_initialize(server: _Server, reply: dict[str, Any]) -> None:
    _initialize(server)
    reply.update(server.call(_tools_list(_ENVELOPE)))


@when("the client sends initialize and then tools/call carrying the protocol-version key")
def _when_tool_call_after_initialize(server: _Server, reply: dict[str, Any]) -> None:
    _initialize(server)
    reply.update(
        server.call(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "gflow_list_tools", "arguments": {}, "_meta": _ENVELOPE},
            }
        )
    )


@then("the tool call returns a result")
def _then_tool_result(reply: dict[str, Any]) -> None:
    assert "error" not in reply, reply
    assert reply["result"].get("isError") is not True, reply


@when("the client sends ping, then initialize, then tools/list carrying the protocol-version key")
def _when_ping_first(server: _Server, reply: dict[str, Any]) -> None:
    assert "result" in server.call({"jsonrpc": "2.0", "id": 9, "method": "ping"})
    _initialize(server)
    reply.update(server.call(_tools_list(_ENVELOPE)))


@when("the client sends tools/list carrying the protocol-version key first")
def _when_enveloped_first(server: _Server, reply: dict[str, Any]) -> None:
    reply.update(server.call(_tools_list(_ENVELOPE)))


@then("tools/list returns the gflow tools")
def _then_tools(reply: dict[str, Any]) -> None:
    assert "error" not in reply, reply
    names = {tool["name"] for tool in reply["result"]["tools"]}
    assert "gflow_get_credits" in names


@then("a later initialize is refused as unsupported")
def _then_initialize_refused(server: _Server) -> None:
    reply = server.call(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "bdd", "version": "0"},
            },
        }
    )
    assert reply["error"]["code"] == UNSUPPORTED_PROTOCOL_VERSION, reply
