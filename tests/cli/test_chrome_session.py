"""One Chrome approval is reused only while the interactive session is open."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from gflow_cli.chrome_devtools_mcp import chrome_session, run_chrome
from gflow_cli.cli_chrome_session import ProjectSelection, _dispatch, interactive_session


@pytest.mark.asyncio
async def test_interactive_commands_reuse_one_connection_and_close_it() -> None:
    events = []
    session = SimpleNamespace(
        initialize=AsyncMock(),
        call_tool=AsyncMock(return_value=SimpleNamespace(is_error=False, structured_content={})),
    )

    @asynccontextmanager
    async def transport(_params):
        events.append("open")
        try:
            yield object(), object()
        finally:
            events.append("closed")

    @asynccontextmanager
    async def client(*_args):
        yield session

    async def use_connection():
        async with chrome_session() as connected:
            assert connected is session
            events.append("command")

    def dispatch(*_args, **_kwargs):
        run_chrome(use_connection())

    with (
        patch("gflow_cli.chrome_devtools_mcp.stdio_client", transport),
        patch("gflow_cli.chrome_devtools_mcp.ClientSession", client),
        patch("builtins.input", side_effect=["gflow auth chrome-list", "auth chrome-list", "exit"]),
        patch("gflow_cli.cli.main.main", side_effect=dispatch),
    ):
        await interactive_session()
    assert events == ["open", "command", "command", "closed"]
    session.call_tool.assert_awaited_once_with("list_pages", {})


def test_only_chrome_commands_are_accepted() -> None:
    with patch("gflow_cli.cli.main.main") as main:
        assert _dispatch("image t2i --prompt hello")
        main.assert_not_called()
        assert _dispatch("exit") is False


def test_one_project_is_discovered_and_reused() -> None:
    state = ProjectSelection()
    project = "https://flow.google.com/project/11111111-1111-4111-8111-111111111111"
    with (
        patch(
            "gflow_cli.cli_chrome_session.discover_accounts",
            new_callable=AsyncMock,
            return_value=[("one@example.com", project)],
        ) as discover,
        patch("gflow_cli.cli.main.main") as main,
    ):
        _dispatch("image chrome-t2i --check", state)
        _dispatch("image chrome-t2i --check", state)
    assert discover.call_count == 1
    assert main.call_count == 2
    assert main.call_args.kwargs["args"] == [
        "image",
        "chrome-t2i",
        "--check",
        "--project-url",
        project,
        "--account",
        "one@example.com",
    ]


def test_multiple_projects_require_choice_and_allow_reselection() -> None:
    state = ProjectSelection()
    rows = [
        ("one@example.com", "https://flow.google.com/project/one"),
        ("two@example.com", "https://flow.google.com/project/two"),
    ]
    with (
        patch(
            "gflow_cli.cli_chrome_session.discover_accounts",
            new_callable=AsyncMock,
            return_value=rows,
        ),
        patch("gflow_cli.cli_chrome_session.click.prompt", side_effect=[2, 1]),
        patch("gflow_cli.cli.main.main") as main,
    ):
        _dispatch("image chrome-t2i --check", state)
        assert main.call_args.kwargs["args"][-1] == "two@example.com"
        _dispatch("project", state)
        _dispatch("image chrome-t2i --check", state)
        assert main.call_args.kwargs["args"][-1] == "one@example.com"


def test_unknown_account_and_explicit_values_do_not_select_wrong_project() -> None:
    state = ProjectSelection()
    with (
        patch(
            "gflow_cli.cli_chrome_session.discover_accounts",
            new_callable=AsyncMock,
            return_value=[(None, "url")],
        ),
        patch("gflow_cli.cli.main.main") as main,
    ):
        _dispatch("image chrome-t2i --check", state)
        main.assert_not_called()
        _dispatch("image chrome-t2i --check --project-url url --account owner@example.com", state)
        assert main.call_count == 1
