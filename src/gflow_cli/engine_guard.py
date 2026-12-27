"""The only import point of ``async_playwright``: its error messages carry no secrets.

When an HTTP request dies, the engine appends its log to the error message: every request
header (``cookie``, ``authorization``) and the full address, signature included. That text
reaches logs, consoles, MCP replies and the database, so it is dropped where it is built.
Page actions quote the page's HTML instead, in the message or in its log: signed links in it
are redacted and the rest is kept.
"""

from __future__ import annotations

import functools
import importlib
import sys
from typing import Any

from playwright.async_api import async_playwright

from gflow_cli.data.redaction import scrub_secrets

__all__ = ["async_playwright", "guard_engine"]


def _replace(package: str, original: Any, guarded: Any) -> None:
    """Modules of the engine import the function by name, so each copy is replaced."""
    for name, module in list(sys.modules.items()):
        if name.startswith(f"{package}.") and vars(module).get(original.__name__) is original:
            setattr(module, original.__name__, guarded)


def guard_engine(package: str, prefix: str = "") -> None:
    """Keep request logs and signed links out of the errors of *package* (``playwright``, or
    ``patchright``, whose module names start with ``_``).

    Raises when the engine no longer has a function: a silent miss would leak again.
    """
    connection: Any = importlib.import_module(f"{package}._impl.{prefix}connection")
    waiter: Any = importlib.import_module(f"{package}._impl.{prefix}waiter")
    build = connection.format_call_log
    parse = connection.parse_error
    recorded = waiter.format_log_recording
    if hasattr(build, "__wrapped__"):
        return

    @functools.wraps(build)
    def without_requests(log: list[str] | None) -> str:
        # The engine marks a request with an arrow right and a response with an arrow left.
        if any("→ " in entry or "← " in entry for entry in log or ()):
            return ""
        return scrub_secrets(build(log))

    @functools.wraps(parse)
    def without_links(error: dict[str, Any], *args: Any) -> Any:
        # Playwright passes the error in an envelope, patchright the error itself.
        serialized = error.get("error") or error
        for part in ("message", "stack"):
            if serialized.get(part):
                serialized[part] = scrub_secrets(serialized[part])
        return parse(error, *args)

    @functools.wraps(recorded)
    def recorded_without_links(log: list[str]) -> str:
        return scrub_secrets(recorded(log))

    _replace(package, build, without_requests)
    _replace(package, parse, without_links)
    _replace(package, recorded, recorded_without_links)


guard_engine("playwright")
