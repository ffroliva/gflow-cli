"""A page closed after the submit click is not a retryable closed browser (#1761).

From the click to the parsed reply no media id is known yet, but Flow may already have
accepted the submit. Reported as ``BrowserSessionClosedError`` (exit 15), whose class
means "recreate the client and retry", that window invites a second billed submit.
A page closed before the click has submitted nothing and stays retryable.

The same classification against Playwright's real closed-page error is proven in a
browser by ``tests/e2e/test_closed_page_after_click_bdd.py``.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from gflow_cli.api._flow_session import _is_target_closed  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.transports import _mc_common, _mc_submit_observe
from gflow_cli.api.transports._mc_common import IMAGE_SUBMIT_RPC
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.errors import GFlowError

CLOSED = "Target page, context or browser has been closed"
PROJECT = "11111111-2222-3333-4444-555555555555"
BUDGET_S = 8.0
_FAST_S = 4.0


class _Button:
    """The submit button; closes the page at the step the test names."""

    def __init__(self, page: _Page) -> None:
        self._page = page

    @property
    def first(self) -> _Button:
        return self

    def filter(self, **_: object) -> _Button:
        return self

    async def count(self) -> int:
        return 1

    async def is_enabled(self) -> bool:
        if self._page.close_at == "enable":
            raise PlaywrightError(CLOSED)
        return True

    async def click(self, **_: object) -> None:
        self._page.clicks += 1
        if self._page.close_at == "click":
            raise PlaywrightError(CLOSED)
        if self._page.close_at == "after_click":
            # The click lands, then the page closes: only its `close` event says so.
            self._page.fire_close()
        if self._page.close_at == "listing":
            # The submit reply body is lost, so the run reads the project listing.
            for handler in self._page.handlers.get("response", []):
                await handler(_LostReply())
        if self._page.close_at == "lost_then_closed":
            # The image reply body is lost, then the page closes before recovery reads it.
            for handler in self._page.handlers.get("response", []):
                await handler(_LostReply(_IMAGE_URL))
            self._page.fire_close()


_VIDEO_URL = "https://flow.google.com/_/batchexecute?rpcids=eb1hJf"
_IMAGE_URL = f"https://flow.google.com/_/batchexecute?rpcids={IMAGE_SUBMIT_RPC}"


class _LostReply:
    status = 200
    request = None

    def __init__(self, url: str = _VIDEO_URL) -> None:
        self.url = url

    async def text(self) -> str:
        raise PlaywrightError("Network.getResponseBody: No resource with given identifier")


class _Page:
    """Just enough Page for the submit observers; no MagicMock (truthy attributes)."""

    url = f"https://flow.google.com/project/{PROJECT}"

    def __init__(self, close_at: str) -> None:
        self.close_at = close_at
        self.clicks = 0
        self.handlers: dict[str, list[Any]] = {}

    def locator(self, _selector: str) -> _Button:
        return _Button(self)

    def on(self, event: str, handler: Any) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def fire_close(self) -> None:
        for handler in list(self.handlers.get("close", [])):
            handler(self)

    def remove_listener(self, event: str, handler: Any) -> None:
        self.handlers[event].remove(handler)

    async def route(self, *_: object) -> None:
        return None

    async def unroute(self, *_: object) -> None:
        return None


@pytest.fixture
def composer(monkeypatch: pytest.MonkeyPatch) -> MigratedComposer:
    async def closed_listing(_self: object, page: _Page, *_: object, **__: object) -> Any:
        # As in production: a closed page makes the listing read return None, not raise.
        page.fire_close()
        return None

    async def no_grid(_page: object) -> None:
        return None

    monkeypatch.setattr(MigratedComposer, "_read_listing", closed_listing)
    monkeypatch.setattr(_mc_submit_observe, "_grid_images", no_grid)
    # Short enough that a red run ends; long enough that waiting it out fails `_FAST_S`.
    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_REPLY_BUDGET_S", BUDGET_S)
    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", BUDGET_S)
    monkeypatch.setattr(_mc_common, "IMAGE_RECOVERY_S", BUDGET_S)
    return MigratedComposer()


def _assert_reconcile(error: BaseException) -> None:
    assert isinstance(error, GFlowError), type(error)
    assert error.retryable is False
    assert error.charged == "maybe"
    assert error.to_problem_details()["next_action"] == "reconcile"  # what every surface emits
    assert "page closed after submit was clicked" in (error.detail or "")


@pytest.mark.asyncio
@pytest.mark.parametrize("close_at", ["click", "after_click", "listing"])
async def test_a_page_closed_after_the_video_click_reads_reconcile(
    composer: MigratedComposer, monkeypatch: pytest.MonkeyPatch, close_at: str
) -> None:
    if close_at == "listing":
        # The listing case waits out the reply budget before reading the project listing;
        # a short budget reaches _read_listing without idling for BUDGET_S (8 s).
        monkeypatch.setattr(_mc_submit_observe, "SUBMIT_REPLY_BUDGET_S", 0.05)
    page = _Page(close_at)
    started = time.monotonic()
    with pytest.raises(Exception) as caught:
        await composer.submit_and_observe(
            page,  # pyright: ignore[reportArgumentType]
            poll_timeout_s=BUDGET_S,
            on_started=None,
            project_id=PROJECT,
            adopt_ids=("upload-1",),
        )
    _assert_reconcile(caught.value)
    if close_at == "after_click":  # the listing case waits for its reply before reading
        assert time.monotonic() - started < _FAST_S, "the reply wait outlived the closed page"
    assert page.clicks == 1


@pytest.mark.asyncio
async def test_a_page_closed_before_the_video_click_stays_a_closed_browser(
    composer: MigratedComposer,
) -> None:
    page = _Page("enable")
    with pytest.raises(PlaywrightError) as caught:
        await composer.submit_and_observe(
            page,  # pyright: ignore[reportArgumentType]
            poll_timeout_s=1.0,
            on_started=None,
            project_id=PROJECT,
        )
    assert _is_target_closed(caught.value)  # the session maps it to exit 15, retryable
    assert page.clicks == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("close_at", ["click", "after_click", "lost_then_closed"])
async def test_a_page_closed_after_the_image_click_reads_reconcile(
    composer: MigratedComposer, monkeypatch: pytest.MonkeyPatch, close_at: str
) -> None:
    page = _Page(close_at)

    async def gate(_self: object, page: _Page) -> _Button:
        return _Button(page)

    monkeypatch.setattr(MigratedComposer, "_pre_submit_gate", gate)
    started = time.monotonic()
    with pytest.raises(Exception) as caught:
        await composer.submit_images_and_observe(
            page,  # pyright: ignore[reportArgumentType]
            GenerateImageRequest(prompt="a blue cup"),
        )
    _assert_reconcile(caught.value)
    assert time.monotonic() - started < _FAST_S, "the reply wait outlived the closed page"
    assert page.clicks == 1


@pytest.mark.asyncio
async def test_a_page_closed_before_the_image_click_stays_a_closed_browser(
    composer: MigratedComposer, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = _Page("enable")

    async def gate(_self: object, page: _Page) -> _Button:
        return _Button(page)

    monkeypatch.setattr(MigratedComposer, "_pre_submit_gate", gate)
    with pytest.raises(PlaywrightError) as caught:
        await composer.submit_images_and_observe(
            page,  # pyright: ignore[reportArgumentType]
            GenerateImageRequest(prompt="a blue cup"),
        )
    assert _is_target_closed(caught.value)
    assert page.clicks == 0
