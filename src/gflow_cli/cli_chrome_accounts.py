"""List signed-in accounts visible in owner-approved Chrome Flow tabs."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

import click

from gflow_cli._cli_helpers import spends_credits
from gflow_cli.chrome_devtools_mcp import call_tool, chrome_session, run_chrome
from gflow_cli.cli_chrome_i2v import FlowPage, nodes, unique_node

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from mcp import ClientSession

_DISCOVERY_TIMEOUT_S = 30


@asynccontextmanager
async def account_panel(page: FlowPage) -> AsyncGenerator[str]:
    tree = await page.snapshot()
    opened = False
    try:
        if not any(n.get("name") == "Close account panel" for n in nodes(tree)):
            await page.click(tree, "button", "Account details")
            opened = True
            tree = await page.snapshot()
        yield unique_node(tree, "button", "Close account panel")
    finally:
        if opened:
            tree = await page.snapshot()
            await page.click(tree, "button", "Close account panel")


async def _read_panel(page: FlowPage, expression: str) -> object:
    async with account_panel(page) as close_id:
        script = (
            "(close) => {const panel=close.closest('flow-account-panel'); "
            "if (!panel) return null; const emails=(panel.innerText || '')"
            ".match(/[\\w.+-]+@[\\w.-]+\\.[A-Za-z]{2,}/g) || []; "
            "if (emails.length !== 1) return null; "
            f"{expression}"
            "}"
        )
        result: object = await page.invoke(
            "evaluate_script",
            args=[close_id],
            function=script,
            dialogAction="dismiss",
            waitForStableDom=False,
        )
        message = (
            cast("dict[str, Any]", result).get("message") if isinstance(result, dict) else None
        )
        match = (
            re.search(r"```json\s*(.*?)\s*```", message, re.S) if isinstance(message, str) else None
        )
        return json.loads(match.group(1)) if match else None


def _check_account(account: object) -> str:
    if not isinstance(account, str) or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", account):
        raise ValueError("The Flow account panel did not show one recognizable account.")
    return account


async def read_account(page: FlowPage) -> str:
    """Read only the visible account panel and restore its previous state."""
    return _check_account(await _read_panel(page, "return emails[0];"))


async def read_account_balance(page: FlowPage) -> tuple[str, int]:
    value = await _read_panel(
        page,
        r"""const links = [...panel.querySelectorAll('a')].filter(a => a.getClientRects().length);
        const amounts = links.map(a => (a.innerText || '').trim().match(
            /^(\d+|\d{1,3}(?:,\d{3})+)\s+(?:AI\s+)?credits?$/i
        )).filter(Boolean);
        if (amounts.length !== 1) return null;
        return [emails[0], Number(amounts[0][1].replace(/,/g, ''))];""",
    )
    if not isinstance(value, list):
        raise ValueError("The visible Flow account balance was unavailable or ambiguous.")
    values = cast("list[object]", value)
    if len(values) != 2 or type(values[1]) is not int or values[1] < 0:
        raise ValueError("The visible Flow account balance was invalid.")
    return _check_account(values[0]), values[1]


async def flow_project_pages(session: ClientSession) -> list[tuple[int, str]]:
    listing: object = await call_tool(session, "list_pages", {})
    if not isinstance(listing, dict):
        raise ValueError("Chrome did not return its page list.")
    raw: object = cast("dict[str, Any]", listing).get("pages")
    if not isinstance(raw, list):
        raise ValueError("Chrome did not return its page list.")
    pages: list[tuple[int, str]] = []
    for item in cast("list[object]", raw):
        if not isinstance(item, dict):
            continue
        row = cast("dict[str, Any]", item)
        page_id, url = row.get("id"), row.get("url")
        if (
            isinstance(page_id, int)
            and isinstance(url, str)
            and re.fullmatch(r"https://flow\.google\.com/project/[0-9a-fA-F-]{36}", url)
        ):
            pages.append((page_id, url))
    return pages


async def discover_accounts() -> list[tuple[str | None, str]]:
    """Inspect open Flow project tabs without reading browser profile stores."""
    failure: Exception | None = None
    accounts: list[tuple[str | None, str]] = []
    async with chrome_session() as session:
        try:
            for page_id, url in await flow_project_pages(session):
                try:
                    account = await read_account(FlowPage(session, page_id, url))
                except (ValueError, KeyError):
                    account = None
                pair = (account, url)
                if pair not in accounts:
                    accounts.append(pair)
        except Exception as exc:
            failure = exc
    if failure is not None:
        raise ValueError("Could not inspect every open Flow project tab safely.") from failure
    return accounts


@spends_credits(False)
@click.command("chrome-list")
def chrome_accounts() -> None:
    """List accounts in existing Chrome Flow project tabs without signing in again."""
    try:
        accounts = run_chrome(asyncio.wait_for(discover_accounts(), timeout=_DISCOVERY_TIMEOUT_S))
    except TimeoutError as exc:
        raise click.ClickException(
            "Chrome account discovery timed out. Check Chrome and its connection approval."
        ) from exc
    except Exception as exc:
        raise click.ClickException(
            "Chrome account discovery failed. Check Chrome connection approval and Flow tabs."
        ) from exc
    if not accounts:
        click.echo("No open Flow project tabs in the connected Chrome session.")
        return
    for account, project in accounts:
        click.echo(f"{account or 'account unavailable'}\t{project}")
