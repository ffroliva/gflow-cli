"""`gflow tools run` against a loopback stub whose reply stops at the token limit (#1793).

Runs the console script as a user would, with the LLM endpoint pointed at a loopback stub, so it
needs no Flow account, no browser, no network and no credits. The control arm returns a complete
reply through the same stub, so a failure of the cut-off arm cannot be a broken harness.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_config]

_STORYBOARD = "Panel 1: a lighthouse at dusk.\nPanel 2: a keeper climbs the stairs."


def _stub(finish_reason: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — http.server's handler name
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            body = json.dumps(
                {
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": _STORYBOARD},
                            "finish_reason": finish_reason,
                        }
                    ]
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — base signature
            pass

    return Handler


@pytest.fixture
def run_tool(tmp_path: Path) -> Iterator[object]:
    exe = shutil.which("gflow", path=str(Path(sys.executable).parent))
    assert exe is not None
    servers: list[ThreadingHTTPServer] = []

    def run(finish_reason: str) -> subprocess.CompletedProcess[str]:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _stub(finish_reason))
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GFLOW_CLI_")}
        env |= {
            "GFLOW_CLI_HOME": str(tmp_path / "home"),
            "GFLOW_CLI_LLM_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
            "GFLOW_CLI_LLM_API_KEY": "stub-key",
            "GFLOW_CLI_LLM_MODEL": "stub-model",
            "GFLOW_CLI_UPDATE_CHECK": "0",
            "GFLOW_CLI_TELEMETRY": "0",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }
        return subprocess.run(
            [exe, "tools", "run", "storyboard", "a lighthouse keeper", "--panels", "2", "--json"],
            capture_output=True,
            encoding="utf-8",
            env=env,
            cwd=tmp_path,
            timeout=120,
            check=False,
        )

    yield run
    for server in servers:
        server.shutdown()
        server.server_close()


def test_a_reply_cut_off_at_the_token_limit_is_refused(run_tool) -> None:  # type: ignore[no-untyped-def]
    result = run_tool("length")

    assert result.returncode == 6, result.stderr
    error = json.loads(result.stdout)["error"]
    assert error["class"] == "NetworkError"
    assert error["charged"] == "no"
    assert error["next_action"] == "fix_input"
    assert "token limit" in error["detail"]
    assert "fewer panels" in error["remediation_hint"]


def test_control_a_complete_reply_through_the_same_stub_is_expanded(run_tool) -> None:  # type: ignore[no-untyped-def]
    result = run_tool("stop")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["was_expanded"] is True
    assert "Panel 2" in payload["expanded"]
