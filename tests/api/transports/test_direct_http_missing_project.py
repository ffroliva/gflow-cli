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
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.transports.direct_http import _session
from gflow_cli.api.transports.direct_http._gateway import _client
from gflow_cli.api.transports.direct_http._session import _project_shell, record_found_project
from gflow_cli.config import Settings
from gflow_cli.errors import EXIT_CODE_MAP, ConfigurationError
from tests.api.transports.test_direct_http_gateway import (
    _SHELL_HTML,
    _TOKENS,
    _ogiz0b_reply,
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


@pytest.mark.asyncio
async def test_created_project_migrated_skips_ngnc2_and_is_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prof_a = tmp_path / "prof_a"
    prof_b = tmp_path / "prof_b"
    client = FlowApiClient(
        profile_dir=prof_a, settings=Settings(home=tmp_path, flow_host="flow.google.com")
    )

    async def fake_checkout() -> object:
        return _page()

    async def fake_create(_page_arg: object, title: str) -> ProjectInfo:
        return ProjectInfo(project_id="created-migrated-1", title=title)

    monkeypatch.setattr(client, "_checkout_page", fake_checkout)
    monkeypatch.setattr(client, "_checkin_page", lambda _p: None)
    monkeypatch.setattr("gflow_cli.api.transports.migrated_composer.create_project", fake_create)

    created = await client.create_project("My project")
    assert created.project_id == "created-migrated-1"

    flow = _Flow(httpx.Response(200, text=_frame("ngNC2", ["any", ["Title"]])))
    assert await _shell_for(flow, prof_a, created.project_id) == _TOKENS
    assert flow.posted == []  # same profile + created project skips ngNC2 (#1931)

    assert await _shell_for(flow, prof_a, "other-project") == _TOKENS
    assert flow.posted == ["ngNC2"]

    assert await _shell_for(flow, prof_b, created.project_id) == _TOKENS
    assert flow.posted == ["ngNC2", "ngNC2"]


@pytest.mark.asyncio
async def test_created_project_labs_route_skips_ngnc2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prof = tmp_path / "prof_labs"
    client = FlowApiClient(
        profile_dir=prof, settings=Settings(home=tmp_path, flow_host="labs.google")
    )

    async def fake_post_json(_route: object, _body: object, **_kw: object) -> dict[str, Any]:
        return {
            "result": {
                "data": {
                    "json": {
                        "result": {"projectId": "labs-1", "projectInfo": {"projectTitle": "T"}}
                    }
                }
            }
        }

    monkeypatch.setattr(client, "_post_json", fake_post_json)
    created = await client.create_project("T")
    assert created.project_id == "labs-1"

    flow = _Flow(httpx.Response(200, text=_frame("ngNC2", ["labs-1", ["T"]])))
    assert await _shell_for(flow, prof, "labs-1") == _TOKENS
    assert flow.posted == []


@pytest.mark.asyncio
async def test_failed_create_project_does_not_seed_found_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prof = tmp_path / "prof_fail"
    client = FlowApiClient(
        profile_dir=prof, settings=Settings(home=tmp_path, flow_host="flow.google.com")
    )

    async def fake_checkout() -> object:
        return _page()

    async def fake_fail(_page_arg: object, _title: str) -> ProjectInfo:
        raise RuntimeError("create failed")

    monkeypatch.setattr(client, "_checkout_page", fake_checkout)
    monkeypatch.setattr(client, "_checkin_page", lambda _p: None)
    monkeypatch.setattr("gflow_cli.api.transports.migrated_composer.create_project", fake_fail)

    with pytest.raises(RuntimeError, match="create failed"):
        await client.create_project("Boom")

    assert _session._found_projects == set()


def test_record_found_project_ignores_blank_or_non_str_project_id(tmp_path: Path) -> None:
    for bad in ("", "   ", ["unexpected-list"], 123):
        record_found_project(tmp_path, bad)
    assert _session._found_projects == set()


@pytest.mark.asyncio
async def test_create_to_direct_submit_skips_ngnc2_even_across_path_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub_mint_and_body: list[str]
) -> None:
    prof_real = tmp_path / "prof_alias"
    prof_real.mkdir()
    (tmp_path / "other").mkdir()
    prof_alias = tmp_path / "other" / ".." / "prof_alias"  # unequal Path, same directory
    assert prof_alias != prof_real

    client = FlowApiClient(
        profile_dir=prof_alias, settings=Settings(home=tmp_path, flow_host="flow.google.com")
    )

    async def fake_checkout() -> object:
        return _page()

    async def fake_create(_page_arg: object, title: str) -> ProjectInfo:
        return ProjectInfo(project_id="created-e2e-1", title=title)

    monkeypatch.setattr(client, "_checkout_page", fake_checkout)
    monkeypatch.setattr(client, "_checkin_page", lambda _p: None)
    monkeypatch.setattr("gflow_cli.api.transports.migrated_composer.create_project", fake_create)

    created = await client.create_project("My project")

    posted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=_SHELL_HTML)
        rpcid = request.url.params["rpcids"]
        posted.append(rpcid)
        if rpcid == "ogiZ0b":
            return httpx.Response(200, text=_ogiz0b_reply())
        return httpx.Response(500)

    transport = _transport(prof_real.resolve(), handler)
    ui = _watch_ui(transport)
    images = await transport.generate_images(
        project_id=created.project_id, request=GenerateImageRequest(prompt="x")
    )
    assert len(images) == 1
    assert posted == ["ogiZ0b"]  # ngNC2 skipped across path alias -> direct ogiZ0b only
    assert stub_mint_and_body == ["mint"]
    assert ui == []


@pytest.fixture
def stub_mint_and_body(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    events: list[str] = []

    async def mint(_self: Any, action: str) -> str:
        events.append("mint")
        return "mock_token"

    monkeypatch.setattr("gflow_cli.api.recaptcha.TokenMinter.mint", mint)
    return events
