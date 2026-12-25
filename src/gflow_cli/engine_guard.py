"""The only import point of ``async_playwright``: a failed request's log is not kept.

When an HTTP request dies, the engine appends its log to the error message: every request
header (``cookie``, ``authorization``) and the full address, signature included. That text
reaches logs, consoles, MCP replies and the database, so it is dropped where it is built.
Logs of page actions carry no headers and are kept.
"""

from __future__ import annotations

import functools
import importlib
from typing import Any

from playwright.async_api import async_playwright

__all__ = ["async_playwright", "guard_engine"]


def guard_engine(package: str, module: str = "connection") -> None:
    """Make *package* (``playwright`` or ``patchright``) leave request logs out of its errors.

    Raises when the engine no longer has the function: a silent miss would leak again.
    """
    connection: Any = importlib.import_module(f"{package}._impl.{module}")
    build = connection.format_call_log
    if hasattr(build, "__wrapped__"):
        return

    @functools.wraps(build)
    def without_requests(log: list[str] | None) -> str:
        # The engine marks a request with an arrow right and a response with an arrow left.
        if any("→ " in entry or "← " in entry for entry in log or ()):
            return ""
        return build(log)

    connection.format_call_log = without_requests


guard_engine("playwright")
