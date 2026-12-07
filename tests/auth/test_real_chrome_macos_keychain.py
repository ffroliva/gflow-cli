"""macOS cookie-encryption parity between Playwright and gflow's bare Chrome launch (#1787).

Chrome on macOS encrypts cookie values with a key held in the login Keychain unless it
runs with ``--use-mock-keychain``, which Playwright's launcher passes by default. A
profile written by Playwright can therefore be read back by a bare Chrome launch only
when that launch passes the same switch.

Hermetic: a local HTTP server sets the cookie, no Google account and no network. It runs
only on macOS with Google Chrome installed; CI runs it on the macOS leg of
``profile-lease-matrix``.
"""

from __future__ import annotations

import http.server
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS Keychain behaviour")

COOKIE_NAME = "gflow_1787"
COOKIE_VALUE = "mock-keychain-parity"


class _SetCookie(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        # Max-Age makes it a persistent cookie, so Chrome writes it, encrypted, to disk.
        self.send_header("Set-Cookie", f"{COOKIE_NAME}={COOKIE_VALUE}; Max-Age=3600; Path=/")
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body>ok</body></html>")

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - stdlib name
        return


@pytest.fixture
def chrome_exe() -> str:
    from gflow_cli.auth.real_chrome import find_chrome_executable

    exe = find_chrome_executable()
    if not exe:
        pytest.skip("Google Chrome is not installed on this machine")
    return exe


@pytest.fixture
def cookie_url() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SetCookie)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()


@pytest.fixture
def playwright_profile(tmp_path: Path, cookie_url: str, chrome_exe: str) -> Path:
    """A profile whose cookie was written by a Playwright launch (mock keychain)."""
    from playwright.sync_api import sync_playwright

    profile = tmp_path / "profile"
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            str(profile), channel="chrome", headless=True
        )
        context.new_page().goto(cookie_url)
        assert any(c["name"] == COOKIE_NAME for c in context.cookies())
        context.close()  # a clean close flushes the cookie store to disk
    return profile


def _bare_chrome_cookie_value(chrome_exe: str, profile: Path, *, mock_keychain: bool) -> str | None:
    """Launch Chrome the way gflow's fallback does and read the cookie back over CDP."""
    from playwright.sync_api import sync_playwright

    from gflow_cli.auth.real_chrome import _build_chrome_args

    args = _build_chrome_args(chrome_exe, profile, headless=False)
    if not mock_keychain:
        args.remove("--use-mock-keychain")
    # Swap the Flow URL for a blank page and open a CDP port, for this test only.
    args[-1:] = ["--remote-debugging-port=0", "about:blank"]
    port_file = profile / "DevToolsActivePort"
    port_file.unlink(missing_ok=True)
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
    try:
        deadline = time.monotonic() + 15
        while not port_file.exists() or not port_file.read_text().strip():
            if time.monotonic() > deadline or proc.poll() is not None:
                pytest.fail("bare Chrome did not open its DevTools port within 15 s")
            time.sleep(0.1)
        port = port_file.read_text().splitlines()[0]
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            cookies = browser.contexts[0].cookies()
            browser.close()
        return next((c["value"] for c in cookies if c["name"] == COOKIE_NAME), None)
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)


def test_bare_chrome_reads_a_playwright_cookie_with_the_mock_keychain(
    chrome_exe: str, playwright_profile: Path
) -> None:
    value = _bare_chrome_cookie_value(chrome_exe, playwright_profile, mock_keychain=True)
    assert value == COOKIE_VALUE


def test_bare_chrome_without_the_mock_keychain_is_recorded(
    chrome_exe: str, playwright_profile: Path, record_property: Callable[[str, object], None]
) -> None:
    """Observation only: whether the real Keychain drops the cookie is not asserted."""
    value = _bare_chrome_cookie_value(chrome_exe, playwright_profile, mock_keychain=False)
    record_property("cookie_survived_without_mock_keychain", value == COOKIE_VALUE)
    print(f"#1787 without --use-mock-keychain: cookie value read back = {value!r}")
