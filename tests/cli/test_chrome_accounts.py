"""Discover accounts from owner-approved existing Flow tabs."""

import asyncio
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.cli_chrome_accounts import chrome_accounts, discover_accounts, read_account


@pytest.mark.asyncio
async def test_discovers_only_flow_projects_and_preserves_tab_identity() -> None:
    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    pages = [
        {"id": 1, "url": project},
        {"id": 2, "url": "https://example.com/"},
        {"id": 3, "url": project},
    ]

    @asynccontextmanager
    async def session():
        yield object()

    with (
        patch("gflow_cli.cli_chrome_accounts.chrome_session", session),
        patch(
            "gflow_cli.cli_chrome_accounts.call_tool", new=AsyncMock(return_value={"pages": pages})
        ),
        patch(
            "gflow_cli.cli_chrome_accounts.read_account",
            new=AsyncMock(side_effect=["one@example.com", "two@example.com"]),
        ) as read,
    ):
        result = await discover_accounts()
    assert result == [("one@example.com", project), ("two@example.com", project)]
    assert [call.args[0].page_id for call in read.await_args_list] == [1, 3]


@pytest.mark.asyncio
async def test_unavailable_tab_does_not_hide_other_account() -> None:
    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"

    @asynccontextmanager
    async def session():
        yield object()

    with (
        patch("gflow_cli.cli_chrome_accounts.chrome_session", session),
        patch(
            "gflow_cli.cli_chrome_accounts.call_tool",
            new=AsyncMock(
                return_value={"pages": [{"id": 1, "url": project}, {"id": 2, "url": project}]}
            ),
        ),
        patch(
            "gflow_cli.cli_chrome_accounts.read_account",
            new=AsyncMock(side_effect=[ValueError("unavailable"), "owner@example.com"]),
        ),
    ):
        result = await discover_accounts()
    assert result == [(None, project), ("owner@example.com", project)]


def test_no_open_project_reports_next_step() -> None:
    with patch("gflow_cli.cli_chrome_accounts.discover_accounts", new=AsyncMock(return_value=[])):
        result = CliRunner().invoke(chrome_accounts)
    assert result.exit_code == 0
    assert "No open Flow project tabs" in result.output


def test_unresponsive_chrome_has_a_bounded_failure() -> None:
    async def stalled():
        await asyncio.sleep(10)
        return []

    with (
        patch("gflow_cli.cli_chrome_accounts.discover_accounts", stalled),
        patch("gflow_cli.cli_chrome_accounts._DISCOVERY_TIMEOUT_S", 0.01),
    ):
        result = CliRunner().invoke(chrome_accounts)
    assert result.exit_code != 0
    assert "timed out" in result.output


def test_stalled_stdio_server_does_not_hold_command_open(tmp_path) -> None:
    from mcp import StdioServerParameters

    server = tmp_path / "slow_server.py"
    server.write_text(
        "import asyncio\n"
        "from mcp.server.mcpserver import MCPServer\n"
        "m = MCPServer('fixture')\n"
        "@m.tool()\n"
        "async def list_pages() -> dict:\n"
        "    await asyncio.sleep(60)\n"
        "    return {'pages': []}\n"
        "m.run()\n"
    )

    def fixture_params(*, command, args):
        return StdioServerParameters(command=sys.executable, args=[str(server)])

    with (
        patch("gflow_cli.chrome_devtools_mcp.StdioServerParameters", fixture_params),
        patch("gflow_cli.cli_chrome_accounts._DISCOVERY_TIMEOUT_S", 2),
    ):
        result = CliRunner().invoke(chrome_accounts)
    assert result.exit_code != 0
    assert "timed out" in result.output


@pytest.mark.asyncio
async def test_read_account_scopes_to_panel_and_closes_it() -> None:
    closed = {"children": [{"id": "open", "role": "button", "name": "Account details"}]}
    opened = {"children": [{"id": "close", "role": "button", "name": "Close account panel"}]}
    page = SimpleNamespace(
        snapshot=AsyncMock(side_effect=[closed, opened, opened]),
        click=AsyncMock(),
        invoke=AsyncMock(return_value={"message": '```json\n"one@example.com"\n```'}),
    )
    assert await read_account(page) == "one@example.com"
    assert page.click.await_count == 2
    assert "close.closest('flow-account-panel')" in page.invoke.await_args.kwargs["function"]


@pytest.mark.asyncio
async def test_read_account_restores_panel_after_snapshot_failure() -> None:
    closed = {"children": [{"id": "open", "role": "button", "name": "Account details"}]}
    opened = {"children": [{"id": "close", "role": "button", "name": "Close account panel"}]}
    page = SimpleNamespace(
        snapshot=AsyncMock(side_effect=[closed, ValueError("snapshot failed"), opened]),
        click=AsyncMock(),
    )
    with pytest.raises(ValueError, match="snapshot failed"):
        await read_account(page)
    assert page.click.await_count == 2
