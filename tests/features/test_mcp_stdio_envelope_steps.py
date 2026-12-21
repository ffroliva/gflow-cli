"""#2218: ``gflow mcp run`` serves enveloped requests on a connection opened with initialize.

Offline: the subprocess is the real stdio server, no Flow, no profile, no credits.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from typing import Any

import pytest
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
    def __init__(self, home: str) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-c", "from gflow_cli.cli import main; main()", "mcp", "run"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={**os.environ, "PYTHONUTF8": "1", "GFLOW_CLI_HOME": home},
        )

    def call(self, message: dict[str, Any]) -> dict[str, Any]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            self.proc.kill()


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
def server(tmp_path: Any) -> Iterator[_Server]:
    started = _Server(str(tmp_path))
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


@when("the client sends initialize and then a plain tools/list")
def _when_plain_after_initialize(server: _Server, reply: dict[str, Any]) -> None:
    _initialize(server)
    reply.update(server.call(_tools_list({})))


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
    assert "error" in reply, reply
