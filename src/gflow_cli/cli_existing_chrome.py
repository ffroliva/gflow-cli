"""Read-only connection check for an explicitly selected Chrome Flow tab."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, cast
from urllib.parse import urlsplit

import click
from playwright.async_api import async_playwright

from gflow_cli._cli_helpers import spends_credits
from gflow_cli.chrome_devtools_mcp import call_tool, chrome_session, run_chrome

if TYPE_CHECKING:
    from collections.abc import Sequence

    from playwright.async_api import BrowserContext, Page


def validate_endpoint(endpoint: str) -> str:
    """Accept only a user-provided numeric IPv4 loopback debugging endpoint."""
    parsed = urlsplit(endpoint)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Endpoint must be an HTTP loopback URL with a port.") from exc
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Endpoint must be an HTTP loopback URL with a port.")
    return endpoint.rstrip("/")


def find_project_page(contexts: Sequence[BrowserContext], project_url: str) -> Page:
    """Reject absent and ambiguous tabs rather than choosing an account implicitly."""
    matches = [page for context in contexts for page in context.pages if page.url == project_url]
    if not matches:
        raise ValueError("No matching Flow project tab is open in this Chrome connection.")
    if len(matches) != 1:
        raise ValueError("Multiple matching Flow project tabs are open; keep only one.")
    return matches[0]


def find_mcp_page(pages: list[dict[str, object]], project_url: str, page_id: int | None) -> int:
    """Select only the exact user-specified Flow project, without implicit account choice."""
    matches = [p for p in pages if p.get("url") == project_url and isinstance(p.get("id"), int)]
    if page_id is not None:
        if not any(p["id"] == page_id for p in matches):
            raise ValueError("The selected tab does not match the requested Flow project URL.")
        return page_id
    if not matches:
        raise ValueError("No matching Flow project tab is open in this Chrome connection.")
    if len(matches) != 1:
        ids = ", ".join(str(p["id"]) for p in matches)
        raise ValueError(f"Multiple matching Flow project tabs ({ids}); specify --page-id.")
    return int(str(matches[0]["id"]))


async def check_mcp_connection(project_url: str, page_id: int | None) -> int:
    """Check the owner-approved Chrome connection without inspecting page content."""
    failure: ValueError | None = None
    selected: int | None = None
    async with chrome_session() as session:
        try:
            result: object = await call_tool(session, "list_pages", {})
            if not isinstance(result, dict):
                raise ValueError("Chrome DevTools did not return a structured page list.")
            structured = cast("dict[str, object]", result)
            raw = structured.get("pages")
            if not isinstance(raw, list):
                raise ValueError("Chrome DevTools did not return a structured page list.")
            raw_pages = cast("list[object]", raw)
            pages = [cast("dict[str, object]", p) for p in raw_pages if isinstance(p, dict)]
            selected = find_mcp_page(pages, project_url, page_id)
        except ValueError as exc:
            failure = exc
    if failure is not None:
        raise failure
    assert selected is not None
    return selected


async def check_connection(endpoint: str, project_url: str) -> None:
    """Connect and select a tab without reading page contents or changing browser state."""
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(endpoint, timeout=10000)
        find_project_page(browser.contexts, project_url)


@spends_credits(False)
@click.command("chrome-check")
@click.option("--endpoint", help="User-approved Chrome HTTP debugging endpoint.")
@click.option("--auto-connect", is_flag=True, help="Use the official Chrome DevTools MCP server.")
@click.option("--page-id", type=click.IntRange(min=0), help="Exact Chrome DevTools page ID.")
@click.option("--project-url", required=True, help="Exact URL of the open Flow project tab.")
def chrome_check(
    endpoint: str | None, auto_connect: bool, page_id: int | None, project_url: str
) -> None:
    """Check only whether one selected Flow tab is reachable; no generation is performed."""
    try:
        if bool(endpoint) == auto_connect:
            raise ValueError("Choose exactly one of --auto-connect or --endpoint.")
        if page_id is not None and not auto_connect:
            raise ValueError("--page-id requires --auto-connect.")
        if not re.fullmatch(r"https://flow\.google\.com/project/[0-9a-fA-F-]{36}", project_url):
            raise ValueError("Project URL must be an exact flow.google.com project URL.")
        selected: int | None = None
        if auto_connect:
            selected = run_chrome(check_mcp_connection(project_url, page_id))
        elif endpoint is not None:
            asyncio.run(check_connection(validate_endpoint(endpoint), project_url))
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    except Exception as exc:
        raise click.ClickException(
            "Chrome connection check failed. Confirm Chrome is running, remote debugging "
            "is enabled, and the incoming connection is approved."
        ) from exc
    detail = f" Page ID: {selected}." if selected is not None else ""
    click.echo(
        f"One matching Flow tab is reachable.{detail} Account and generation are not verified."
    )
