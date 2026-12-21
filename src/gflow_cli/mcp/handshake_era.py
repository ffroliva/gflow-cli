"""Serve a client that stamps the 2026-07-28 envelope on a connection it opened with ``initialize``.

The SDK picks a connection's protocol era from the client's first request and refuses an
enveloped request on a handshake connection (-32600, "this connection serves the handshake
protocol era"). Claude Desktop opens with ``initialize`` and then stamps the version key
on every call, so every tool call failed (#2218). The client has already chosen the
handshake era, so this adapter drops that one key from the requests that follow and the SDK
serves them in that era.

shortcut: stdio only (``gflow mcp run``); ``gflow serve`` runs the SDK's HTTP loop. Remove
this module once the SDK accepts the key on a handshake connection.
"""

from __future__ import annotations

from types import TracebackType
from typing import TYPE_CHECKING, Any, Self, cast

import anyio
from mcp.shared.message import SessionMessage
from mcp.types import PROTOCOL_VERSION_META_KEY, JSONRPCRequest

if TYPE_CHECKING:
    from mcp.shared._stream_protocols import ReadStream


class HandshakeEraReadStream:
    """A ``ReadStream`` that removes the envelope version key once ``initialize`` opened it."""

    def __init__(self, inner: ReadStream[SessionMessage | Exception]) -> None:
        self._inner = inner
        # None until the first request decides the era, as the SDK decides it.
        self._opened_with_initialize: bool | None = None

    @property
    def last_context(self) -> Any:
        return getattr(self._inner, "last_context", None)

    async def receive(self) -> SessionMessage | Exception:
        item = await self._inner.receive()
        if isinstance(item, SessionMessage) and isinstance(item.message, JSONRPCRequest):
            self._strip(item.message)
        return item

    def _strip(self, request: JSONRPCRequest) -> None:
        if self._opened_with_initialize is None:
            self._opened_with_initialize = request.method == "initialize"
        if not self._opened_with_initialize or request.method == "initialize":
            return
        meta = (request.params or {}).get("_meta")
        if isinstance(meta, dict):
            cast("dict[str, Any]", meta).pop(PROTOCOL_VERSION_META_KEY, None)

    async def aclose(self) -> None:
        await self._inner.aclose()

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> SessionMessage | Exception:
        try:
            return await self.receive()
        except anyio.EndOfStream:
            raise StopAsyncIteration from None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool | None:
        await self.aclose()
        return None
