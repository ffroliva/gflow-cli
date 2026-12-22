"""A refusal stated on the agent channel's stream is typed like the classic layout's (#2226).

Flow sends it as one WebChannel frame that the page aborts on, so the recorded body is empty
and the composer's error row is all gflow saw. The frame below is the one the reporter read
from the stream.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import pytest

from gflow_cli.api.transports import _mc_submit_observe as observe
from gflow_cli.api.transports._mc_channel_refusal import channel_refusal, channel_refusal_reasons
from gflow_cli.errors import WafRejectionError, exit_code_for

FRAME = (
    '[[2,{"__sm__":{"status":[[[7,"reCAPTCHA evaluation failed",'
    '[["type.googleapis.com/google.rpc.ErrorInfo",["PUBLIC_ERROR_UNUSUAL_ACTIVITY"]]]]]]}}],'
    '[3,["close"]]]'
)
# The wire adds a length line, and a chunked reply may add its own size line around it.
WIRE = f"{len(FRAME)}\n{FRAME}"


def test_the_reason_is_read_from_the_reported_frame() -> None:
    assert channel_refusal_reasons(WIRE) == ("PUBLIC_ERROR_UNUSUAL_ACTIVITY",)


@pytest.mark.parametrize(
    "chunk",
    [
        "",
        '[[2,{"__sm__":{"status":[[[7,"no reason stated"]]]}}]]',  # a bare status is not a refusal
        '[[1,{"text":"hello"}]]',
        '[["type.googleapis.com/google.rpc.ErrorInfo",["PUBLIC_ERROR_UNUSUAL_ACTIVITY"]]]',
    ],
)
def test_a_chunk_without_a_stated_reason_is_not_a_refusal(chunk: str) -> None:
    assert channel_refusal_reasons(chunk) == ()


def test_unusual_activity_is_the_classic_waf_refusal() -> None:
    err = channel_refusal(("PUBLIC_ERROR_UNUSUAL_ACTIVITY",))

    assert isinstance(err, WafRejectionError)
    assert exit_code_for(err) == 10
    assert (err.charged, err.next_action, err.retryable) == ("maybe", "reconcile", False)
    assert "cooldown" in (err.remediation_hint or "")
    assert "ACCOUNT_SAFETY" in (err.remediation_hint or "")


def test_another_reason_keeps_the_composer_error() -> None:
    assert channel_refusal(("PUBLIC_ERROR_SOMETHING_ELSE",)) is None


class _CdpSession:
    """The part of a CDP session the watch uses: an ``on`` registry and ``send``."""

    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.buffered = ""  # what streamResourceContent hands back as already received
        self.detached = False

    def on(self, event: str, handler: Any) -> None:
        self.handlers[event] = handler

    async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.sent.append((method, params or {}))
        if method == "Network.streamResourceContent" and self.buffered:
            return {"bufferedData": base64.b64encode(self.buffered.encode()).decode()}
        return {}

    def emit(self, event: str, params: dict[str, Any]) -> None:
        self.handlers[event](params)

    async def detach(self) -> None:
        self.detached = True


class _Page:
    def __init__(self, session: _CdpSession, *, agent: bool = True) -> None:
        self.session = session
        self.agent = agent
        self.context = self

    async def new_cdp_session(self, _page: Any) -> _CdpSession:
        return self.session

    async def evaluate(self, script: str, *_: Any) -> bool:
        return self.agent and script == observe._AGENT_LAYOUT_JS  # pyright: ignore[reportPrivateUsage]

    def on(self, *_: Any) -> None:
        return None

    def remove_listener(self, *_: Any) -> None:
        return None


def _channel_request(rid: str, url_tail: str = "channel?VER=8&RID=rpc") -> dict[str, Any]:
    url = f"https://aisandbox-pa-webchannel.clients6.google.com/v1/flowCreationAgent/streamCreationAgentChat/{url_tail}"
    return {"requestId": rid, "request": {"url": url, "method": "GET"}}


def _data(rid: str, text: str) -> dict[str, Any]:
    return {"requestId": rid, "data": base64.b64encode(text.encode()).decode()}


async def test_a_refusal_frame_on_the_channel_ends_the_wait_as_the_waf_refusal() -> None:
    session = _CdpSession()
    async with observe._closed_or_composer_error(_Page(session)) as closed:  # pyright: ignore[reportArgumentType, reportPrivateUsage]
        session.emit("Network.requestWillBeSent", _channel_request("r1"))
        await asyncio.sleep(0)
        session.emit("Network.dataReceived", _data("r1", WIRE))
        done, _ = await asyncio.wait({closed}, timeout=1)

    assert done
    err = closed.result()
    assert isinstance(err, WafRejectionError)
    assert exit_code_for(err) == 10
    assert ("Network.streamResourceContent", {"requestId": "r1"}) in session.sent


async def test_another_request_is_not_read() -> None:
    session = _CdpSession()
    async with observe._closed_or_composer_error(_Page(session)) as closed:  # pyright: ignore[reportArgumentType, reportPrivateUsage]
        other = {"requestId": "r2", "request": {"url": "https://x.example/batchexecute"}}
        session.emit("Network.requestWillBeSent", other)
        await asyncio.sleep(0)
        session.emit("Network.dataReceived", _data("r2", WIRE))
        done, _ = await asyncio.wait({closed}, timeout=0.05)

    assert not done
    assert session.sent == [("Network.enable", {})]


async def test_a_reply_lost_before_the_frame_keeps_waiting() -> None:
    session = _CdpSession()
    lost = True
    async with observe._closed_or_composer_error(  # pyright: ignore[reportPrivateUsage]
        _Page(session),  # pyright: ignore[reportArgumentType]
        lost=lambda: lost,
    ) as closed:
        session.emit("Network.requestWillBeSent", _channel_request("r1"))
        await asyncio.sleep(0)
        session.emit("Network.dataReceived", _data("r1", WIRE))
        done, _ = await asyncio.wait({closed}, timeout=0.05)

    assert not done  # that run may be billed, and a status reply can still deliver it


async def test_a_page_without_cdp_leaves_the_composer_error_as_it_was() -> None:
    class _NoCdp(_Page):
        async def new_cdp_session(self, _page: Any) -> Any:
            raise RuntimeError("not a Chromium page")

    session = _CdpSession()
    async with observe._closed_or_composer_error(_NoCdp(session)) as closed:  # pyright: ignore[reportArgumentType, reportPrivateUsage]
        done, _ = await asyncio.wait({closed}, timeout=0.05)

    assert not done
    assert session.handlers == {}  # nothing was subscribed, so the run waits as before


async def test_a_classic_page_opens_no_cdp_session() -> None:
    session = _CdpSession()
    async with observe._closed_or_composer_error(_Page(session, agent=False)) as closed:  # pyright: ignore[reportArgumentType, reportPrivateUsage]
        done, _ = await asyncio.wait({closed}, timeout=0.05)

    assert not done
    assert session.sent == [] and session.handlers == {}


async def test_a_multi_result_run_is_not_watched() -> None:
    session = _CdpSession()
    async with observe._closed_or_composer_error(_Page(session), watch=False) as closed:  # pyright: ignore[reportArgumentType, reportPrivateUsage]
        done, _ = await asyncio.wait({closed}, timeout=0.05)

    assert not done
    assert session.sent == []


async def test_the_session_is_detached_when_the_wait_ends() -> None:
    session = _CdpSession()
    async with observe._closed_or_composer_error(_Page(session)):  # pyright: ignore[reportArgumentType, reportPrivateUsage]
        pass

    assert session.detached


async def test_chunks_received_before_streaming_was_enabled_come_first() -> None:
    session = _CdpSession()
    half = len(WIRE) // 2
    session.buffered = WIRE[:half]
    async with observe._closed_or_composer_error(_Page(session)) as closed:  # pyright: ignore[reportArgumentType, reportPrivateUsage]
        session.emit("Network.requestWillBeSent", _channel_request("r1"))
        session.emit("Network.dataReceived", _data("r1", WIRE[half:]))  # arrives first
        await asyncio.sleep(0.05)  # then the buffered head is handed back
        done, _ = await asyncio.wait({closed}, timeout=1)

    assert done
    assert isinstance(closed.result(), WafRejectionError)


async def test_a_frame_split_across_chunks_is_read_once_whole() -> None:
    session = _CdpSession()
    async with observe._closed_or_composer_error(_Page(session)) as closed:  # pyright: ignore[reportArgumentType, reportPrivateUsage]
        session.emit("Network.requestWillBeSent", _channel_request("r1"))
        await asyncio.sleep(0)
        for part in (WIRE[:40], WIRE[40:90], WIRE[90:]):
            session.emit("Network.dataReceived", _data("r1", part))
        done, _ = await asyncio.wait({closed}, timeout=1)

    assert done
    assert isinstance(closed.result(), WafRejectionError)


async def test_data_past_the_cap_is_not_read() -> None:
    session = _CdpSession()
    async with observe._closed_or_composer_error(_Page(session)) as closed:  # pyright: ignore[reportArgumentType, reportPrivateUsage]
        session.emit("Network.requestWillBeSent", _channel_request("r1"))
        await asyncio.sleep(0)
        session.emit("Network.dataReceived", _data("r1", "x" * 70000))
        session.emit("Network.dataReceived", _data("r1", WIRE))
        done, _ = await asyncio.wait({closed}, timeout=0.05)

    assert not done  # a refusal is a short frame at the head of the stream


async def test_a_cancelled_entry_detaches_the_session_it_opened() -> None:
    from gflow_cli.api.transports._mc_channel_refusal import ChannelRefusalWatch

    class _Cancelled(_CdpSession):
        async def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            raise asyncio.CancelledError

    session = _Cancelled()
    with pytest.raises(asyncio.CancelledError):
        await ChannelRefusalWatch(_Page(session), lambda: False).__aenter__()  # pyright: ignore[reportArgumentType]

    assert session.detached
