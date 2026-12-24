"""Client for Google's Chrome DevTools MCP server, using its stdio interface."""

from __future__ import annotations

import asyncio
import re
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, TypeVar

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Coroutine

_session: ClientSession | None = None
_loop: asyncio.AbstractEventLoop | None = None
_T = TypeVar("_T")


def run_chrome(operation: Coroutine[Any, Any, _T]) -> _T:
    """Run on the persistent session loop when called from its command thread."""
    if _loop is not None:
        return asyncio.run_coroutine_threadsafe(operation, _loop).result()
    return asyncio.run(operation)


def session_is_active() -> bool:
    return _session is not None


@asynccontextmanager
async def persistent_chrome_session() -> AsyncGenerator[None]:
    """Keep one explicitly approved Chrome connection for an interactive session."""
    global _session, _loop
    if _session is not None:
        raise RuntimeError("A Chrome session is already active.")
    async with chrome_session() as session:
        _session, _loop = session, asyncio.get_running_loop()
        try:
            yield
        finally:
            _session, _loop = None, None


@asynccontextmanager
async def chrome_session() -> AsyncGenerator[ClientSession]:
    """Connect using the published package and Chrome's owner-approved auto-connect."""
    if _session is not None:
        yield _session
        return
    params = StdioServerParameters(
        command="npx",
        args=[
            "--yes",
            "chrome-devtools-mcp@1.17.0",
            "--autoConnect",
            "--experimentalStructuredContent",
        ],
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


def _text_page_list(text: str) -> dict[str, list[dict[str, object]]]:
    """Extract exact Flow project URLs from the official textual page-list format."""
    pages: list[dict[str, object]] = []
    seen: set[int] = set()
    lines = text.splitlines()
    headers = [i for i, line in enumerate(lines) if line == "## Pages"]
    if len(headers) != 1:
        raise ValueError("Chrome did not return a recognizable page list.")
    for line in lines[headers[0] + 1 :]:
        if line.startswith("## "):
            break
        row = re.fullmatch(r"\s*(\d+): (.+)", line)
        if not row:
            continue
        page_id = int(row.group(1))
        if page_id in seen:
            raise ValueError("Chrome returned duplicate page IDs.")
        seen.add(page_id)
        value = row.group(2).removesuffix(" [selected]")
        if value.endswith(")") and " (" in value:
            value = value.rsplit(" (", 1)[1][:-1]
        if value in ("https://flow.google.com", "https://flow.google.com/") or re.fullmatch(
            r"https://flow\.google\.com/project/[0-9a-fA-F-]{36}", value
        ):
            pages.append({"id": page_id, "url": value})
    return {"pages": pages}


async def call_tool(session: ClientSession, name: str, arguments: dict[str, Any]) -> Any:
    """Prefer structured output; normalize textual page lists without logging tab data."""
    result = await session.call_tool(name, arguments)
    if result.is_error:
        if any(
            isinstance(block, TextContent) and "Could not find DevToolsActivePort" in block.text
            for block in getattr(result, "content", [])
        ):
            raise ValueError(
                "Chrome DevTools could not connect. In running Chrome, enable remote debugging "
                "at chrome://inspect/#remote-debugging, then approve the connection prompt."
            )
        raise ValueError(f"Chrome DevTools tool {name} failed; check the Chrome approval prompt.")
    if name == "list_pages" and result.structured_content is None:
        text = "\n".join(block.text for block in result.content if isinstance(block, TextContent))
        return _text_page_list(text)
    return result.structured_content
