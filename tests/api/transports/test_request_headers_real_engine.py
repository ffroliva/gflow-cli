"""A lost connection must not put request headers into text, with the real Playwright engine.

A loopback server drops the connection, so the error is the engine's own. Values are made up.
No browser, no Flow.
"""

from __future__ import annotations

import ast
import inspect
import socket
import sys
import threading
import traceback
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import structlog
from playwright._impl import connection as engine_connection

from gflow_cli import image_batch, observability
from gflow_cli.api._engine import resolve_async_playwright
from gflow_cli.api.extend_chain import _poll_failure  # pyright: ignore[reportPrivateUsage]
from gflow_cli.config import BrowserEngine, LogFormat
from gflow_cli.engine_guard import guard_engine
from gflow_cli.services import log_secrets, movie_run

_SECRETS = ("FAKECOOKIE12345", "FAKEBEARER12345")
_HEADERS = {
    "cookie": f"fakesession={_SECRETS[0]}",
    "authorization": f"Bearer {_SECRETS[1]}",
}


def _leaks(text: str) -> bool:
    return any(secret in text for secret in _SECRETS)


@pytest.fixture
def dead_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    server = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.recv(4096)

    threading.Thread(target=serve, daemon=True).start()
    yield f"http://127.0.0.1:{server.getsockname()[1]}/x"
    server.close()


async def _engine_error(
    url: str, method: str = "post", engine: BrowserEngine = BrowserEngine.PLAYWRIGHT
) -> Exception:
    async with resolve_async_playwright(engine)() as playwright:
        context = await playwright.request.new_context(extra_http_headers=_HEADERS)
        with pytest.raises(Exception) as caught:
            await getattr(context, method)(url)
        await context.dispose()
    return caught.value


async def test_the_engine_itself_quotes_the_headers(
    dead_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: without this, the tests below could pass on an engine that quotes nothing."""
    build = inspect.unwrap(engine_connection.format_call_log)
    monkeypatch.setattr(engine_connection, "format_call_log", build)
    assert _leaks(str(await _engine_error(dead_url)))


@pytest.mark.parametrize("log_format", [LogFormat.JSON, LogFormat.TEXT])
async def test_logs_clean_removes_what_the_unguarded_engine_logged(
    dead_url: str, log_format: LogFormat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The log of an earlier version: the engine's own text, written by gflow's own logger."""
    build = inspect.unwrap(engine_connection.format_call_log)
    monkeypatch.setattr(engine_connection, "format_call_log", build)
    error = await _engine_error(dead_url)
    log = tmp_path / "old.log"
    before = structlog.get_config()
    try:
        with log.open("w", encoding="utf-8") as stream:
            monkeypatch.setattr(sys, "stderr", stream)
            observability.configure_logging(log_format)
            structlog.get_logger("t").warning("lost", exc_info=error, error=str(error))
            monkeypatch.undo()
    finally:
        structlog.configure(**before)
    assert _leaks(log.read_text(encoding="utf-8"))

    assert log_secrets.scan(log, clean=True).cleaned
    text = log.read_text(encoding="utf-8")
    assert not _leaks(text)
    assert "socket hang up" in text
    assert log_secrets.scan(log).values == 0


@pytest.mark.parametrize("method", ["get", "post"])
async def test_the_error_keeps_its_reason_and_drops_the_headers(dead_url: str, method: str) -> None:
    error = await _engine_error(dead_url, method)
    assert not _leaks("".join(traceback.format_exception(error)))
    assert "socket hang up" in str(error)


@pytest.mark.engine_contract
async def test_the_optional_engine_is_guarded_too(dead_url: str) -> None:
    pytest.importorskip("patchright")
    error = await _engine_error(dead_url, engine=BrowserEngine.PATCHRIGHT)
    assert not _leaks(str(error))


@pytest.mark.parametrize("log_format", [LogFormat.JSON, LogFormat.TEXT])
async def test_log_with_traceback_is_clean(
    dead_url: str, log_format: LogFormat, capsys: pytest.CaptureFixture[str]
) -> None:
    error = await _engine_error(dead_url)
    before = structlog.get_config()
    try:
        observability.configure_logging(log_format)
        structlog.get_logger("t").warning("lost", exc_info=error, error=str(error))
    finally:
        structlog.configure(**before)
    logged = capsys.readouterr().err
    assert "socket hang up" in logged
    assert not _leaks(logged)


async def test_video_extend_problem_is_clean(dead_url: str) -> None:
    error = _poll_failure(await _engine_error(dead_url), segment=1, media_id="m")
    assert not _leaks(str(error.to_problem_details()))


async def test_image_batch_reference_failure_is_clean(dead_url: str) -> None:
    error = await _engine_error(dead_url)
    assert not _leaks(image_batch._row_error(error))  # type: ignore[arg-type]


async def test_movie_run_progress_is_clean(dead_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    error = await _engine_error(dead_url)

    async def fail(*_args: Any) -> None:
        raise error

    said: list[str] = []
    monkeypatch.setattr(movie_run, "_fetch_one", fail)
    monkeypatch.setattr(movie_run, "_say", said.append)
    context: Any = SimpleNamespace(errors=[])
    scene: Any = SimpleNamespace(id="s", media_id="m")
    await movie_run._fetch_billed_clip(None, scene, scene, context)  # type: ignore[arg-type]
    assert any("Fetch failed" in line for line in said)
    assert not _leaks("".join(said))


def test_only_the_guard_imports_the_engine_factory() -> None:
    """A module importing it from the engine could start an unguarded one."""
    src = Path(image_batch.__file__).parent
    engines = ("playwright", "patchright")

    def imports_factory(path: Path) -> bool:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                if any(alias.name.split(".")[0] in engines for alias in node.names):
                    return True
            elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in engines:
                names = {alias.name for alias in node.names}
                if names & {"async_playwright", "sync_playwright", "async_api", "sync_api"}:
                    return True
        return False

    assert [p.name for p in src.rglob("*.py") if imports_factory(p)] == ["engine_guard.py"]


def test_a_changed_engine_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(engine_connection, "format_call_log")
    with pytest.raises(AttributeError):
        guard_engine("playwright")


def test_a_page_action_keeps_its_log() -> None:
    assert "waiting for locator" in engine_connection.format_call_log(["  - waiting for locator"])
