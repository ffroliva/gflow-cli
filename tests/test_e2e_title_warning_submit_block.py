"""Offline: the #1804 e2e aborts every request that batches a submit RPC, wherever it sits.

The e2e is marked ``e2e_auth`` (zero credits), so its route handler is the billing guard:
a submit id second in ``rpcids=`` or only in an ``f.req`` frame must still be aborted.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import quote_plus

import pytest

from gflow_cli.api.client import FlowApiClient
from tests.e2e.test_project_title_warnings_e2e import _abort_submits

_URL = "https://flow.google.com/_/AisandboxUi/data/batchexecute"
_SUBMIT = "fZytfe"


class _Route:
    def __init__(self) -> None:
        self.outcome: str | None = None

    async def abort(self) -> None:
        self.outcome = "aborted"

    async def continue_(self) -> None:
        self.outcome = "forwarded"


class _Request:
    def __init__(self, url: str, post_data: str) -> None:
        self.url = url
        self.post_data = post_data


def _body(*rpcids: str) -> str:
    frames = [[rpcid, "[]", None, "generic"] for rpcid in rpcids]
    return "f.req=" + quote_plus(json.dumps([frames]))


def _decide(monkeypatch: pytest.MonkeyPatch, url: str, body: str) -> tuple[str | None, list[str]]:
    handlers: list[Any] = []

    class _Context:
        async def route(self, _pattern: str, handler: Any) -> None:
            handlers.append(handler)

    async def fake_enter(self: FlowApiClient) -> FlowApiClient:
        self._context = _Context()  # type: ignore[assignment]  # noqa: SLF001
        return self

    monkeypatch.setattr(FlowApiClient, "__aenter__", fake_enter)
    captured: list[str] = []
    _abort_submits(monkeypatch, (_SUBMIT,), captured)
    client = FlowApiClient.__new__(FlowApiClient)
    route = _Route()

    async def run() -> None:
        await FlowApiClient.__aenter__(client)
        await handlers[0](route, _Request(url, body))

    asyncio.run(run())
    return route.outcome, captured


def test_a_submit_second_in_the_url_batch_is_aborted(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome, captured = _decide(
        monkeypatch, f"{_URL}?rpcids=uwAyfb,{_SUBMIT}", _body("uwAyfb", _SUBMIT)
    )
    assert (outcome, captured) == ("aborted", [_SUBMIT])


def test_a_submit_only_in_a_later_body_frame_is_aborted(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome, captured = _decide(monkeypatch, f"{_URL}?rpcids=uwAyfb", _body("uwAyfb", _SUBMIT))
    assert (outcome, captured) == ("aborted", [_SUBMIT])


def test_a_body_only_batch_with_a_submit_is_aborted(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome, captured = _decide(monkeypatch, _URL, _body("uwAyfb", _SUBMIT))
    assert (outcome, captured) == ("aborted", [_SUBMIT])


def test_a_batch_with_no_submit_is_forwarded(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome, captured = _decide(monkeypatch, f"{_URL}?rpcids=uwAyfb", _body("uwAyfb", "HTrJv"))
    assert (outcome, captured) == ("forwarded", [])
