"""Read-only selection of an already running Chrome tab."""

import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner
from mcp.types import TextContent

from gflow_cli.chrome_devtools_mcp import call_tool
from gflow_cli.cli_existing_chrome import (
    check_mcp_connection,
    chrome_check,
    find_mcp_page,
    find_project_page,
    validate_endpoint,
)


def test_endpoint_is_strictly_local() -> None:
    assert validate_endpoint("http://127.0.0.1:9222") == "http://127.0.0.1:9222"
    for endpoint in ("http://example.com:9222", "http://localhost:9222/path", "file:///tmp/x"):
        with pytest.raises(ValueError):
            validate_endpoint(endpoint)


def test_select_exactly_one_project_page() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    page = SimpleNamespace(url=url)
    assert find_project_page([SimpleNamespace(pages=[page])], url) is page
    with pytest.raises(ValueError, match="No matching"):
        find_project_page([], url)
    with pytest.raises(ValueError, match="Multiple"):
        find_project_page([SimpleNamespace(pages=[page, page])], url)


def test_invalid_endpoint_fails_before_connecting() -> None:
    result = CliRunner().invoke(
        chrome_check,
        [
            "--endpoint",
            "http://example.com:9222",
            "--project-url",
            "https://flow.google.com/project/11111111-1111-4111-8111-111111111111",
        ],
    )
    assert result.exit_code != 0
    assert "loopback" in result.output


def test_missing_tab_is_reported_without_generation() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    with patch(
        "gflow_cli.cli_existing_chrome.check_connection",
        new=AsyncMock(side_effect=ValueError("No matching Flow project tab is open.")),
    ):
        result = CliRunner().invoke(
            chrome_check,
            ["--endpoint", "http://127.0.0.1:9222", "--project-url", url],
        )
    assert result.exit_code != 0
    assert "No matching Flow project tab" in result.output


def test_mcp_page_selection_rejects_missing_ambiguous_and_wrong_url() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    pages = [{"id": 4, "url": url}, {"id": 8, "url": "https://example.com/"}]
    assert find_mcp_page(pages, url, 4) == 4
    assert find_mcp_page(pages, url, None) == 4
    with pytest.raises(ValueError, match="selected tab"):
        find_mcp_page(pages, url, 8)
    with pytest.raises(ValueError, match="Multiple"):
        find_mcp_page(pages + [{"id": 9, "url": url}], url, None)
    with pytest.raises(ValueError, match="No matching"):
        find_mcp_page([], url, None)


def test_auto_connect_routes_to_mcp_without_endpoint() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    with patch("gflow_cli.cli_existing_chrome.check_mcp_connection", new=AsyncMock()) as check:
        result = CliRunner().invoke(chrome_check, ["--auto-connect", "--project-url", url])
    assert result.exit_code == 0
    check.assert_awaited_once_with(url, None)


def test_connection_options_are_exclusive() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    result = CliRunner().invoke(
        chrome_check,
        ["--auto-connect", "--endpoint", "http://127.0.0.1:9222", "--project-url", url],
    )
    assert result.exit_code != 0


@pytest.mark.asyncio
async def test_mcp_tool_result_and_error_are_handled() -> None:
    session = SimpleNamespace(call_tool=AsyncMock())
    session.call_tool.return_value = SimpleNamespace(
        is_error=False, structured_content={"pages": []}
    )
    assert await call_tool(session, "list_pages", {}) == {"pages": []}
    session.call_tool.return_value = SimpleNamespace(is_error=True, structured_content=None)
    with pytest.raises(ValueError, match="list_pages"):
        await call_tool(session, "list_pages", {})


@pytest.mark.asyncio
async def test_mcp_missing_connection_reports_setup_without_exposing_paths() -> None:
    session = SimpleNamespace(call_tool=AsyncMock())
    session.call_tool.return_value = SimpleNamespace(
        is_error=True,
        content=[
            TextContent(type="text", text="Could not find DevToolsActivePort at /private/path")
        ],
    )
    with pytest.raises(ValueError, match="chrome://inspect/#remote-debugging") as exc:
        await call_tool(session, "list_pages", {})
    assert "/private/path" not in str(exc.value)


@pytest.mark.asyncio
async def test_mcp_check_lists_pages_and_selects_only_requested_project() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    session = SimpleNamespace(call_tool=AsyncMock())
    session.call_tool.return_value = SimpleNamespace(
        is_error=False, structured_content={"pages": [{"id": 4, "url": url}]}
    )

    @asynccontextmanager
    async def fake_session():
        yield session

    with patch("gflow_cli.cli_existing_chrome.chrome_session", fake_session):
        await check_mcp_connection(url, 4)
    session.call_tool.assert_awaited_once_with("list_pages", {})


@pytest.mark.asyncio
async def test_text_page_list_handles_titles_and_duplicate_project_tabs() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    text = (
        "## Pages\n"
        f"27: Google Flow – Nov 18 - 14:04 ({url})\n"
        f"41: Google Flow – Nov 18 - 14:04 ({url}) [selected]\n"
    )
    session = SimpleNamespace(call_tool=AsyncMock())
    session.call_tool.return_value = SimpleNamespace(
        is_error=False,
        structured_content=None,
        content=[TextContent(type="text", text=text)],
    )

    @asynccontextmanager
    async def fake_session():
        yield session

    with patch("gflow_cli.cli_existing_chrome.chrome_session", fake_session):
        assert await check_mcp_connection(url, 41) == 41
        with pytest.raises(ValueError, match="Multiple"):
            await check_mcp_connection(url, None)
        with pytest.raises(ValueError, match="selected tab"):
            await check_mcp_connection(url, 42)


@pytest.mark.asyncio
async def test_structured_page_list_takes_precedence_over_text() -> None:
    session = SimpleNamespace(call_tool=AsyncMock())
    session.call_tool.return_value = SimpleNamespace(
        is_error=False,
        structured_content={"pages": []},
        content=[TextContent(type="text", text="untrusted text")],
    )
    assert await call_tool(session, "list_pages", {}) == {"pages": []}


@pytest.mark.asyncio
async def test_text_page_list_includes_only_exact_flow_home() -> None:
    session = SimpleNamespace(call_tool=AsyncMock())
    session.call_tool.return_value = SimpleNamespace(
        is_error=False,
        structured_content=None,
        content=[
            TextContent(
                type="text",
                text=(
                    "## Pages\n1: Flow (https://flow.google.com/)\n"
                    "2: Other (https://flow.google.com.evil.test/)\n"
                ),
            )
        ],
    )
    assert await call_tool(session, "list_pages", {}) == {
        "pages": [{"id": 1, "url": "https://flow.google.com/"}]
    }


@pytest.mark.asyncio
async def test_text_page_list_rejects_spoofed_titles_and_duplicate_ids() -> None:
    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    session = SimpleNamespace(call_tool=AsyncMock())
    result = SimpleNamespace(is_error=False, structured_content=None, content=[])
    session.call_tool.return_value = result
    result.content = [
        TextContent(type="text", text=f"## Pages\n27: ({url}) (https://evil.test/)\n")
    ]
    assert await call_tool(session, "list_pages", {}) == {"pages": []}
    result.content = [
        TextContent(type="text", text=f"## Pages\n27: Title ({url})\n27: https://evil.test/\n")
    ]
    with pytest.raises(ValueError, match="duplicate page IDs"):
        await call_tool(session, "list_pages", {})
    result.content = [TextContent(type="text", text=f"27: Title ({url})\n")]
    with pytest.raises(ValueError, match="recognizable page list"):
        await call_tool(session, "list_pages", {})


@pytest.mark.asyncio
async def test_real_stdio_protocol_with_local_mcp_fixture(tmp_path) -> None:
    from mcp import StdioServerParameters

    url = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    server = tmp_path / "fixture_server.py"
    server.write_text(
        "from mcp.server.mcpserver import MCPServer\n"
        "from pydantic import BaseModel\n"
        "class Page(BaseModel):\n"
        "    id: int\n"
        "    url: str\n"
        "class Pages(BaseModel):\n"
        "    pages: list[Page]\n"
        "m = MCPServer('fixture')\n"
        "@m.tool()\n"
        "def list_pages() -> Pages:\n"
        f"    return Pages(pages=[Page(id=4, url={url!r})])\n"
        "m.run()\n"
    )

    def fixture_params(*, command, args):
        assert command == "npx"
        assert args == [
            "--yes",
            "chrome-devtools-mcp@1.17.0",
            "--autoConnect",
            "--experimentalStructuredContent",
        ]
        return StdioServerParameters(command=sys.executable, args=[str(server)])

    with patch("gflow_cli.chrome_devtools_mcp.StdioServerParameters", fixture_params):
        await check_mcp_connection(url, 4)
        with pytest.raises(ValueError, match="selected tab"):
            await check_mcp_connection(url, 5)
