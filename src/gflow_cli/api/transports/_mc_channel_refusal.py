"""The refusal Flow states on the agent channel's stream (#2226).

On the agent-centric composer Flow refuses a generation as one WebChannel frame on
``flowCreationAgent/streamCreationAgentChat``. The page aborts that request once it has the
chunk, so the recorded body is empty and only the composer's error row was visible. A CDP
session reads the chunk as it arrives, without touching the page.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import re
from collections.abc import Sequence
from typing import Any

import structlog

from gflow_cli.api.refusal import unusual_activity_refusal
from gflow_cli.api.transports._mc_common import DIRECT_COMMAND_CHANNEL_FRAGMENT
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON
from gflow_cli.errors import WafRejectionError

log = structlog.get_logger(__name__)

_ERROR_INFO = re.compile(r'"type\.googleapis\.com/google\.rpc\.ErrorInfo",\s*\[\s*"([A-Z0-9_]+)"')
#: A refusal is one short frame at the head of the stream; later data is not read.
_MAX_BUFFERED = 65536
#: A page whose script never yields does not answer the detach; the run ends without it.
_DETACH_LIMIT_S = 2.0


def channel_refusal_reasons(chunk: str) -> tuple[str, ...]:
    """The ErrorInfo reasons stated at or after a ``__sm__`` status marker. Only a stated
    reason counts: a chunk with no marker, or a bare status, is not a refusal."""
    _, marker, status = chunk.partition('"__sm__"')
    return tuple(_ERROR_INFO.findall(status)) if marker else ()


def channel_refusal(reasons: Sequence[str]) -> WafRejectionError | None:
    """The classic layout's refusal for ``reasons``, or ``None`` when none is typed here.

    ``maybe`` / ``reconcile``, as for the direct command's other refusals: the command was
    sent, and whether a refused channel send bills is not measured, so the project is checked
    before a re-run (the hint also names the cool-down).

    shortcut: only ``PUBLIC_ERROR_UNUSUAL_ACTIVITY`` is typed, and it wins over a more
    specific reason in the same frame; add the content-safety, quota and access reasons when
    a frame states one on this stream."""
    if UNUSUAL_ACTIVITY_REASON not in reasons:
        return None
    return unusual_activity_refusal(
        f"Flow refused the submit on the agent channel: {UNUSUAL_ACTIVITY_REASON}",
        route="webchannel:streamCreationAgentChat",
        charged="maybe",
        next_action="reconcile",
    )


class ChannelRefusalWatch:
    """Reads this run's agent-channel chunks and sets ``ended`` to the typed refusal.

    Opened before gflow's click, so only chunks of this run are read. A page that cannot
    open a CDP session (not Chromium) leaves the composer's error row as the only signal.
    A refusal is stored after a lost reply too: the caller decides which one ends the run."""

    def __init__(self, page: Any) -> None:
        self._page = page
        self.ended: asyncio.Future[Any] | None = None  # the caller binds it after opening
        self._session: Any = None
        self._buffers: dict[str, str] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> ChannelRefusalWatch:
        try:
            self._session = await self._page.context.new_cdp_session(self._page)
            await self._session.send("Network.enable", {})
            self._session.on("Network.requestWillBeSent", self._on_request)
            self._session.on("Network.dataReceived", self._on_data)
        except Exception as exc:  # noqa: BLE001 - without the stream the row watch still runs
            log.debug("migrated.channel_watch_failed", error=type(exc).__name__)
            await self._detach()
        except BaseException:  # a cancelled run: __aexit__ never runs for a failed entry
            await self._detach()
            raise
        return self

    async def __aexit__(self, *_: object) -> None:
        try:
            for task in self._tasks:
                task.cancel()
            if self._tasks:
                await asyncio.wait(self._tasks)
        finally:
            await self._detach()

    async def _detach(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            detach: asyncio.Future[Any] = asyncio.ensure_future(session.detach())
            detach.add_done_callback(lambda done: done.cancelled() or done.exception())
            await asyncio.wait({detach}, timeout=_DETACH_LIMIT_S)  # cancelled, it still detaches

    def _on_request(self, event: dict[str, Any]) -> None:
        if DIRECT_COMMAND_CHANNEL_FRAGMENT not in str(event.get("request", {}).get("url", "")):
            return
        rid = str(event["requestId"])
        self._buffers[rid] = ""
        task = asyncio.get_running_loop().create_task(self._stream(rid))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _stream(self, rid: str) -> None:
        # Chunks that arrived before streaming was enabled come back with the call.
        if self._session is None:  # the run ended before this task started
            return
        with contextlib.suppress(Exception):
            reply: dict[str, Any] = await self._session.send(
                "Network.streamResourceContent", {"requestId": rid}
            )
            if buffered := (reply or {}).get("bufferedData"):
                self._feed(rid, str(buffered), early=True)

    def _on_data(self, event: dict[str, Any]) -> None:
        if data := event.get("data"):
            self._feed(str(event["requestId"]), data)

    def _feed(self, rid: str, data: str, *, early: bool = False) -> None:
        if rid not in self._buffers or self.ended is None or self.ended.done():
            return
        text = base64.b64decode(data).decode("utf-8", "replace")
        held = self._buffers[rid]
        # Chunks that arrived before streaming was enabled come first; the buffer stops growing
        # at the cap so a refusal's head is never cut off.
        self._buffers[rid] = (text + held if early else held + text)[:_MAX_BUFFERED]
        reasons = channel_refusal_reasons(self._buffers[rid])
        refusal = channel_refusal(reasons)
        if refusal is not None:
            log.warning("migrated.channel_refusal", reasons=reasons)
            self.ended.set_result(refusal)
