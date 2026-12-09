"""#1864: the direct route refuses a --project id Flow reads as NOT_FOUND, before any mint.

The page-side check (#974) needs ``/project/<id>`` to load; the direct route sends its write
without waiting for that, and Flow accepts a direct write into a missing project. The check
is Flow's own project read, ``ngNC2``. Only a positive NOT_FOUND (in-band code 5) refuses.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from gflow_cli.api import flow_wire
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.transports.direct_http import _session
from gflow_cli.api.transports.direct_http._gateway import _client
from gflow_cli.api.transports.direct_http._session import _project_shell
from gflow_cli.errors import EXIT_CODE_MAP, ConfigurationError
from tests.api.transports.test_direct_http_gateway import (
    _SHELL_HTML,
    _TOKENS,
    _page,
    _transport,
    _watch_ui,
)

_MISSING = "00000000-0000-0000-0000-000000000000"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Any:
    flow_wire.reset_state()
    monkeypatch.setattr(flow_wire, "getproxies", dict)
    monkeypatch.setattr(_session, "_found_projects", set())


def _frame(rpcid: str, payload: object) -> str:
    row = ["wrb.fr", rpcid, json.dumps(payload), None, None, None, "generic"]
    return f")]}}'\n{json.dumps([row])}"


def _error(rpcid: str, code: int) -> str:
    return f")]}}'\n{json.dumps([['wrb.fr', rpcid, None, None, None, [code], 'generic']])}"


class _Flow:
    """The shell GET, then ``ngNC2`` answered by ``project``; records every POSTed rpcid."""

    def __init__(self, project: Any) -> None:
        self.project = project
        self.posted: list[str] = []
        self.payloads: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=_SHELL_HTML)
        rpcid = request.url.params["rpcids"]
        self.posted.append(rpcid)
        self.payloads.append(request.content.decode())
        if rpcid != "ngNC2":
            return httpx.Response(500)
        if isinstance(self.project, Exception):
            raise self.project
        return self.project


async def _shell_for(flow: _Flow, tmp_path: Path, project_id: str = _MISSING) -> object:
    async with _client(httpx.MockTransport(flow)) as client:
        return await _project_shell(client, _page(), tmp_path, project_id)


@pytest.mark.asyncio
async def test_not_found_is_a_configuration_error_naming_the_id(tmp_path: Path) -> None:
    flow = _Flow(httpx.Response(200, text=_error("ngNC2", 5)))
    with pytest.raises(ConfigurationError) as raised:
        await _shell_for(flow, tmp_path)
    assert EXIT_CODE_MAP[type(raised.value)] == 11
    assert raised.value.retryable is False
    assert _MISSING in raised.value.detail
    assert "not found, or not accessible to this account" in raised.value.detail
    assert "--project" in (raised.value.remediation_hint or "")
    assert flow.posted == ["ngNC2"]
    assert "tools%2FPINHOLE%2Fprojects%2F" + _MISSING in flow.payloads[0]


@pytest.mark.asyncio
async def test_a_found_project_is_read_once_per_process(tmp_path: Path) -> None:
    flow = _Flow(httpx.Response(200, text=_frame("ngNC2", ["proj-123", ["Title"]])))
    assert await _shell_for(flow, tmp_path, "proj-123") == _TOKENS
    assert await _shell_for(flow, tmp_path, "proj-123") == _TOKENS
    assert flow.posted == ["ngNC2"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(500),
        httpx.Response(401),
        httpx.Response(200, text=_error("ngNC2", 7)),  # unmeasured code: left to Flow
        httpx.Response(200, text=_error("ngNC2", 8)),
        httpx.Response(200, text=")]}'\n[]"),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("down"),
    ],
)
async def test_an_unreadable_project_never_blocks_and_is_not_cached(
    tmp_path: Path, answer: Any
) -> None:
    flow = _Flow(answer)
    assert await _shell_for(flow, tmp_path) == _TOKENS
    assert await _shell_for(flow, tmp_path) == _TOKENS
    assert flow.posted == ["ngNC2", "ngNC2"]  # read again: only a found project is cached


@pytest.mark.asyncio
async def test_direct_image_into_a_missing_project_mints_and_sends_nothing(
    tmp_path: Path, stub_mint_and_body: list[str]
) -> None:
    flow = _Flow(httpx.Response(200, text=_error("ngNC2", 5)))
    transport = _transport(tmp_path, flow)
    ui = _watch_ui(transport)
    with pytest.raises(ConfigurationError):
        await transport.generate_images(
            project_id=_MISSING, request=GenerateImageRequest(prompt="x")
        )
    assert flow.posted == ["ngNC2"]  # no ogiZ0b
    assert stub_mint_and_body == []  # no mint
    assert ui == []  # and no UI fallback


@pytest.fixture
def stub_mint_and_body(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    events: list[str] = []

    async def mint(_self: Any, action: str) -> str:
        events.append("mint")
        return "mock_token"

    monkeypatch.setattr("gflow_cli.api.recaptcha.TokenMinter.mint", mint)
    return events
