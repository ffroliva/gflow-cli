"""The Chrome DevTools MCP server is pointed at the right browser.

With a user-approved debugging endpoint (e.g. an AdsPower profile's debug port) the server
must attach to that exact Chrome via ``--browserUrl``; without one it falls back to
owner-approved ``--autoConnect``. This is what lets the generation commands drive a
pre-logged-in profile instead of some other Chrome.
"""

from __future__ import annotations

import pytest

from gflow_cli import chrome_devtools_mcp
from gflow_cli.chrome_devtools_mcp import _mcp_args, chrome_session


def test_browser_url_attaches_to_that_endpoint() -> None:
    args = _mcp_args("http://127.0.0.1:54579")
    assert "--browserUrl" in args
    assert "http://127.0.0.1:54579" in args
    assert args[args.index("--browserUrl") + 1] == "http://127.0.0.1:54579"
    assert "--autoConnect" not in args


def test_no_endpoint_falls_back_to_autoconnect() -> None:
    args = _mcp_args(None)
    assert "--autoConnect" in args
    assert "--browserUrl" not in args


@pytest.mark.asyncio
async def test_endpoint_is_refused_while_another_session_is_active(monkeypatch) -> None:
    monkeypatch.setattr(chrome_devtools_mcp, "_session", object())
    with pytest.raises(ValueError, match="active Chrome session"):
        async with chrome_session("http://127.0.0.1:54579"):
            pass


@pytest.mark.asyncio
async def test_without_endpoint_the_active_session_is_reused(monkeypatch) -> None:
    active = object()
    monkeypatch.setattr(chrome_devtools_mcp, "_session", active)
    async with chrome_session() as session:
        assert session is active
