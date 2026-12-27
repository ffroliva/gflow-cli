"""A lost connection during a clip download, with the real Playwright engine (#2276).

A loopback server answers with a redirect to a made-up signed link and then resets the
connection, so the error is the engine's own and quotes that link. No browser, no Flow.
"""

from __future__ import annotations

import inspect
import socket
import struct
import threading
import traceback
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from playwright._impl import connection as engine_connection
from playwright.async_api import async_playwright

from gflow_cli.api.transports import agent_only_composer, ui_automation
from gflow_cli.api.transports._common import get_signed_media
from gflow_cli.errors import MediaDownloadError

_SECRET = "FAKESECRET"


def _serve(server: socket.socket) -> None:
    port = server.getsockname()[1]
    while True:
        try:
            conn, _ = server.accept()
        except OSError:
            return
        with conn:
            if b"/start" in conn.recv(4096).split(b"\r\n")[0]:
                conn.sendall(
                    f"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:{port}/clip"
                    f"?Signature={_SECRET}\r\nContent-Length: 0\r\n"
                    "Connection: close\r\n\r\n".encode()
                )
            else:  # SO_LINGER 0: close sends a reset, not a FIN
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))


@pytest.fixture
def start_url() -> Iterator[str]:
    server = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=_serve, args=(server,), daemon=True).start()
    yield f"http://127.0.0.1:{server.getsockname()[1]}/start"
    server.close()


@pytest.fixture(autouse=True)
def _loopback_is_not_proxied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")


@asynccontextmanager
async def _engine_page() -> AsyncIterator[Any]:
    async with async_playwright() as playwright:
        context = await playwright.request.new_context()

        class _Page:
            request = context

        yield _Page()
        await context.dispose()


def _assert_link_free(error: BaseException) -> None:
    assert _SECRET not in "".join(traceback.format_exception(error))


async def test_the_engine_quotes_the_link(start_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Control: without this, the two tests below could pass on an engine that quotes nothing."""
    build = engine_connection.format_call_log  # without gflow's guard, see engine_guard
    monkeypatch.setattr(engine_connection, "format_call_log", inspect.unwrap(build))
    async with _engine_page() as page:
        with pytest.raises(Exception) as caught:
            await page.request.get(start_url)
    assert _SECRET in str(caught.value)


async def test_signed_media_download_keeps_the_link_out(start_url: str) -> None:
    async with _engine_page() as page:
        with pytest.raises(MediaDownloadError) as caught:
            await get_signed_media(
                page, start_url, media_id="m", route="r", max_redirects=5, remediation="x"
            )
    _assert_link_free(caught.value)


async def test_agent_only_clip_download_keeps_the_link_out(
    start_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Loopback stands in for the Google host the source must be on.
    monkeypatch.setattr(ui_automation, "_is_allowed_download_host", lambda url: True)

    async def save(media_id: str, body: bytes) -> Path:
        raise AssertionError("nothing was downloaded")

    async with _engine_page() as page:
        with pytest.raises(MediaDownloadError) as caught:
            await agent_only_composer.download_video(page, start_url, "u-1", save)
    _assert_link_free(caught.value)
    assert caught.value.retryable is False  # billed: a re-run would bill again
