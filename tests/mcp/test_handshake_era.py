"""#2218: the adapter drops the envelope version key only on a connection opened with initialize."""

from __future__ import annotations

from typing import Any

import anyio
import pytest
import structlog.testing
from mcp.shared.message import SessionMessage
from mcp.types import PROTOCOL_VERSION_META_KEY, JSONRPCNotification, JSONRPCRequest

from gflow_cli.mcp.handshake_era import HandshakeEraReadStream


class _Inner:
    last_context = "ctx"

    def __init__(self, items: list[Any]) -> None:
        self._items = list(items)
        self.closed = False

    async def receive(self) -> Any:
        if not self._items:
            raise anyio.EndOfStream
        return self._items.pop(0)

    async def aclose(self) -> None:
        self.closed = True


def _req(method: str, meta: dict[str, Any] | None = None, *, id_: int = 1) -> SessionMessage:
    params = None if meta is None else {"_meta": meta}
    return SessionMessage(JSONRPCRequest(jsonrpc="2.0", id=id_, method=method, params=params))


async def _drain(items: list[Any]) -> list[Any]:
    async with HandshakeEraReadStream(_Inner(items)) as stream:  # type: ignore[arg-type]
        return [item async for item in stream]


def _meta(item: SessionMessage) -> dict[str, Any] | None:
    assert isinstance(item.message, JSONRPCRequest)
    return (item.message.params or {}).get("_meta")


@pytest.mark.anyio
async def test_key_is_dropped_after_initialize_and_other_meta_kept() -> None:
    meta = {PROTOCOL_VERSION_META_KEY: "2026-07-28", "progressToken": 7}
    out = await _drain(
        [_req("initialize", {PROTOCOL_VERSION_META_KEY: "x"}), _req("tools/list", meta)]
    )
    assert _meta(out[0]) == {PROTOCOL_VERSION_META_KEY: "x"}  # initialize is left to the SDK
    assert _meta(out[1]) == {"progressToken": 7}


@pytest.mark.anyio
async def test_connection_opened_with_an_enveloped_request_is_untouched() -> None:
    meta = {PROTOCOL_VERSION_META_KEY: "2026-07-28"}
    out = await _drain([_req("tools/list", dict(meta)), _req("tools/call", dict(meta), id_=2)])
    assert [_meta(item) for item in out] == [meta, meta]


@pytest.mark.anyio
async def test_first_request_that_is_plain_and_not_initialize_is_a_handshake_connection() -> None:
    # The SDK serves any connection whose first request is not an enveloped non-initialize
    # request in the handshake era, so a leading ping still gets the later key dropped.
    meta = {PROTOCOL_VERSION_META_KEY: "2026-07-28", "progressToken": 7}
    out = await _drain(
        [_req("ping", {}), _req("initialize", id_=2), _req("tools/list", meta, id_=3)]
    )
    assert _meta(out[2]) == {"progressToken": 7}


@pytest.mark.anyio
async def test_an_initialize_that_carries_the_key_is_left_to_the_sdk() -> None:
    meta = {PROTOCOL_VERSION_META_KEY: "2026-07-28"}
    out = await _drain([_req("initialize", dict(meta)), _req("tools/call", dict(meta), id_=2)])
    assert _meta(out[0]) == meta
    assert _meta(out[1]) == {}


@pytest.mark.anyio
async def test_nothing_is_dropped_before_initialize_arrives() -> None:
    meta = {PROTOCOL_VERSION_META_KEY: "2026-07-28"}
    out = await _drain([_req("ping", {}), _req("tools/list", dict(meta), id_=2)])
    assert _meta(out[1]) == meta  # the SDK's own answer for a call with no handshake stands


@pytest.mark.anyio
async def test_a_notification_does_not_decide_the_era() -> None:
    # Only a request decides (as in the SDK), never an enveloped notification before initialize.
    note = SessionMessage(
        JSONRPCNotification(
            jsonrpc="2.0",
            method="notifications/x",
            params={"_meta": {PROTOCOL_VERSION_META_KEY: "2026-07-28"}},
        )
    )
    meta = {PROTOCOL_VERSION_META_KEY: "2026-07-28"}
    out = await _drain([note, _req("initialize"), _req("tools/list", meta, id_=2)])
    assert _meta(out[2]) == {}


@pytest.mark.anyio
async def test_the_drop_is_logged_once_per_connection() -> None:
    meta = {PROTOCOL_VERSION_META_KEY: "2026-07-28"}
    items = [
        _req("initialize"),
        _req("tools/list", dict(meta), id_=2),
        _req("ping", dict(meta), id_=3),
    ]
    with structlog.testing.capture_logs() as logs:
        await _drain(items)
    assert [entry["event"] for entry in logs] == ["mcp.handshake_era.envelope_key_dropped"]


@pytest.mark.anyio
async def test_requests_without_meta_notifications_and_errors_pass_through() -> None:
    note = SessionMessage(JSONRPCNotification(jsonrpc="2.0", method="notifications/initialized"))
    boom = ValueError("bad line")
    out = await _drain(
        [note, _req("initialize"), _req("ping", None, id_=2), _req("x", {}, id_=3), boom]
    )
    assert out[0] is note
    assert _meta(out[2]) is None
    assert _meta(out[3]) == {}
    assert out[4] is boom


@pytest.mark.anyio
async def test_last_context_and_close_reach_the_inner_stream() -> None:
    inner = _Inner([])
    stream = HandshakeEraReadStream(inner)  # type: ignore[arg-type]
    assert stream.last_context == "ctx"
    await stream.aclose()
    assert inner.closed
