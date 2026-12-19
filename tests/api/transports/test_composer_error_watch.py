"""Offline tests for the reply wait's watch on the agent composer's error row (#2168).

The row's visibility needs a real page and is covered by
``tests/e2e/test_agent_composer_error_row_bdd.py``. These cover the two decisions that need
no browser: what ``_raise_if_ended`` does once a reply was seen, and what happens when the
page cannot be read.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from structlog.testing import capture_logs

from gflow_cli.api.transports import _mc_submit_observe as observe
from gflow_cli.errors import TransportTimeoutError


class _NoVerdicts:
    async def raise_unguarded(self, **_: Any) -> None:
        return None


class _UnreadablePage:
    """A page whose ``evaluate`` fails, from the ``fail_from``-th read on."""

    def __init__(self, fail_from: int = 1) -> None:
        self._reads = 0
        self._fail_from = fail_from

    async def evaluate(self, *_: Any) -> bool:
        self._reads += 1
        if self._reads >= self._fail_from:
            raise RuntimeError("execution context was destroyed")
        return False

    def on(self, *_: Any) -> None:
        return None

    def remove_listener(self, *_: Any) -> None:
        return None


@pytest.mark.parametrize("reply_seen", [True, False])
async def test_composer_error_ends_the_run_only_without_a_reply(reply_seen: bool) -> None:
    loop = asyncio.get_running_loop()
    closed: observe.Ended = loop.create_future()
    closed.set_result(observe._composer_error())  # pyright: ignore[reportPrivateUsage]
    body_lost: asyncio.Future[Any] = loop.create_future()
    if reply_seen:
        body_lost.set_result(None)

    check = observe._raise_if_ended(  # pyright: ignore[reportPrivateUsage]
        loop.create_future(),
        _NoVerdicts(),  # pyright: ignore[reportArgumentType]
        asyncio.Event(),
        closed,
        (loop.create_future(),),
        replied=(body_lost,),
    )

    if reply_seen:
        await check
    else:
        with pytest.raises(TransportTimeoutError) as raised:
            await check
        assert (raised.value.charged, raised.value.next_action) == ("maybe", "reconcile")


async def test_unreadable_card_leaves_the_wait_running() -> None:
    async with observe._closed_or_composer_error(  # pyright: ignore[reportPrivateUsage, reportArgumentType]
        _UnreadablePage()  # pyright: ignore[reportArgumentType]
    ) as closed:
        done, _ = await asyncio.wait({closed}, timeout=0.05)

    assert not done


async def test_failed_poll_stops_the_watch_without_ending_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(observe, "AGENT_COMPOSER_ERROR_POLL_S", 0.001)
    ended: observe.Ended = asyncio.get_running_loop().create_future()

    with capture_logs() as logs:
        await observe._poll_composer_error(  # pyright: ignore[reportPrivateUsage]
            _UnreadablePage(fail_from=2),  # pyright: ignore[reportArgumentType]
            ended,
        )

    assert not ended.done()
    assert [e["error"] for e in logs if e["event"] == "migrated.composer_error_watch_failed"] == [
        "RuntimeError"
    ]
