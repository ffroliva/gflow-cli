"""E2E for typing a refusal read from the agent channel's stream (#2226).

Binds ``tests/features/agent_channel_refusal_e2e.feature``; its ``@e2e`` tags become pytest
markers, see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why a real browser and a real socket.** The chunk is read through a CDP session while the
page aborts the request; a fulfilled route sends no ``dataReceived`` event and a fake page would
answer whatever the test told it to. A local server streams the chunk and holds the response
open, as Flow's WebChannel does. The page carries the agent composer's prompt box, which is
what opens the watch.

**Cost: zero.** Loopback only: no Google, no profile, no Flow request, no credits. The frame is
the one read from Flow's stream and quoted in #2226.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from playwright.async_api import async_playwright
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.api.transports._mc_submit_observe import (
    _closed_or_composer_error,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.errors import WafRejectionError, exit_code_for

scenarios("../features/agent_channel_refusal_e2e.feature")

_PATH = "/v1/flowCreationAgent/streamCreationAgentChat/channel"
_REFUSAL = (
    '[[2,{"__sm__":{"status":[[[7,"reCAPTCHA evaluation failed",'
    '[["type.googleapis.com/google.rpc.ErrorInfo",["PUBLIC_ERROR_UNUSUAL_ACTIVITY"]]]]]]}}],'
    '[3,["close"]]]'
)
_NO_REASON = '[[1,{"text":"working on it"}]]'
_PAGE = (
    "<flow-creative-agent-prompt-box>"
    "<button id='submit'>Send</button>"
    "</flow-creative-agent-prompt-box>"
    "<script>"
    "document.getElementById('submit').onclick = () => {"
    f"const x = new XMLHttpRequest(); x.open('GET', '{_PATH}?VER=8&RID=rpc');"
    "x.onreadystatechange = () => { if (x.readyState >= 3 && x.responseText) x.abort(); };"
    "x.send(); };</script>"
)


def _handler(chunk: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"  # so Transfer-Encoding: chunked is honoured, as on Flow

        def log_message(self, *_: Any) -> None:
            return None

        def do_GET(self) -> None:  # noqa: N802 - http.server's name
            if self.path.startswith(_PATH):
                body = f"{len(chunk)}\n{chunk}".encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header(
                    "X-Content-Type-Options", "nosniff"
                )  # else Chrome holds a short chunk
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    time.sleep(
                        0.5
                    )  # Flow answers after its reCAPTCHA check, seconds after the send
                    self.wfile.write(f"{len(body):x}\r\n".encode() + body + b"\r\n")
                    self.wfile.flush()
                    time.sleep(8)  # Flow holds the stream open; the page aborts first
                except OSError:
                    return
            else:
                page = _PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(page)

    return Handler


@pytest.fixture
def serve() -> Iterator[Any]:
    servers: list[ThreadingHTTPServer] = []

    def start(chunk: str) -> str:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(chunk))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}/"

    yield start
    for server in servers:
        server.shutdown()


@given(
    "a composer page whose submit streams the reported refusal frame and aborts on it",
    target_fixture="url",
)
def refusal_page(serve: Any) -> str:
    return serve(_REFUSAL)


@given("a composer page whose submit streams a chunk with no stated reason", target_fixture="url")
def no_reason_page(serve: Any) -> str:
    return serve(_NO_REASON)


@when(
    parsers.parse("the run waits for a reply with a {budget:d} second budget"),
    target_fixture="outcome",
)
def wait_for_reply(url: str, budget: int) -> dict[str, Any]:
    async def run() -> dict[str, Any]:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.goto(url)
                started = time.monotonic()
                async with _closed_or_composer_error(page) as closed:
                    await page.click("#submit")
                    done, _ = await asyncio.wait({closed}, timeout=budget)
                    error = closed.result() if done else None
                    waited = time.monotonic() - started
                return {"error": error, "seconds": waited, "done": bool(done), "budget": budget}
            finally:
                await browser.close()

    return asyncio.run(run())


@then(parsers.parse("the wait ends within {seconds:d} seconds"))
def ends_within(outcome: dict[str, Any], seconds: int) -> None:
    assert outcome["error"] is not None
    assert outcome["seconds"] < seconds


@then("the run is reported as a WAF rejection, exit 10, to reconcile, never retryable")
def waf_rejection(outcome: dict[str, Any]) -> None:
    err = outcome["error"]
    assert isinstance(err, WafRejectionError)
    assert exit_code_for(err) == 10
    assert (err.next_action, err.retryable) == ("reconcile", False)


@then("the wait sits out its budget")
def sits_out_budget(outcome: dict[str, Any]) -> None:
    assert outcome["error"] is None
    assert outcome["done"] is False  # the wait timed out; it did not end early with no result
    assert outcome["seconds"] >= outcome["budget"] - 0.5
