"""E2E for the reply wait ending on the agent composer's error row (#2168).

Binds ``tests/features/agent_composer_error_row_e2e.feature``; its ``@e2e`` tags become
pytest markers, see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why a real browser.** The wait reads the row's visibility from the page while it waits for
a reply; a fake page would answer whatever the test told it to.

**Cost: zero.** The page is fulfilled by ``page.route``. No Google, no profile, no Flow
request, no credits. The page reproduces the row's structure as Flow rendered it on
2026-12-18: a ``flow-agent-response-header`` inside ``flow-creative-agent-prompt-box`` with a
``report`` icon carrying the ``error-icon`` class, the message and a retry button. Flow's
card holds one such header, the latest run's.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from playwright.async_api import Route, async_playwright
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.api.transports._mc_submit_observe import (
    _closed_or_composer_error,  # pyright: ignore[reportPrivateUsage]
    _raise_if_ended,  # pyright: ignore[reportPrivateUsage]
    _wait_for_outcome,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.errors import GFlowError

scenarios("../features/agent_composer_error_row_e2e.feature")

_ORIGIN = "https://composer.test/"
_ROW = (
    "<flow-agent-response-header><div class='header-row'>"
    "<mat-icon class='mat-icon google-symbols error-icon'>report</mat-icon>"
    "<p>Something went wrong, please try again.</p>"
    "<button><mat-icon class='mat-icon google-symbols'>refresh</mat-icon>Retry</button>"
    "</div></flow-agent-response-header>"
)
_HIDDEN_ROW = f"<div style='display:none'>{_ROW}</div>"


def _page(*, before: str = "", on_click: str = "") -> str:
    """A composer whose card holds ``before``; the submit click runs ``on_click``."""
    return (
        "<flow-creative-agent-prompt-box><div id='card'>"
        f"{before}</div><button id='submit'>Send</button>"
        "</flow-creative-agent-prompt-box><script>"
        "const card = document.getElementById('card');"
        f"document.getElementById('submit').onclick = () => {{ {on_click} }};"
        "</script>"
    )


def _add(html: str, ms: int) -> str:
    return f"setTimeout(() => card.insertAdjacentHTML('beforeend', {json.dumps(html)}), {ms});"


def _clear(ms: int) -> str:
    return f"setTimeout(() => card.replaceChildren(), {ms});"


def _render_again(ms: int) -> str:
    """The card's rows replaced by copies of themselves, in one step."""
    copies = "...[...card.children].map(c => c.cloneNode(true))"
    return f"setTimeout(() => card.replaceChildren({copies}), {ms});"


class _NoVerdicts:  # the one call _raise_if_ended makes on the tracker
    async def raise_unguarded(self, **_: Any) -> None:
        return None


def _setup(html: str, **extra: Any) -> dict[str, Any]:
    return {"html": html, "close": False, "reply_ms": None, "lost_ms": None, **extra}


@given(
    parsers.parse("a composer page that shows an error row {ms:d} ms after the submit click"),
    target_fixture="setup",
)
def row_after_click(ms: int) -> dict[str, Any]:
    return _setup(_page(on_click=_add(_ROW, ms)))


@given("a composer page that already shows an error row before the click", target_fixture="setup")
def row_before_click() -> dict[str, Any]:
    return _setup(_page(before=_ROW))


@given(
    "a composer page that renders its earlier error row again after the click and then replies",
    target_fixture="setup",
)
def row_rendered_again() -> dict[str, Any]:
    return _setup(_page(before=_ROW, on_click=_render_again(300)), reply_ms=2500)


@given(
    "a composer page that clears its earlier error row after the click and later shows a new one",
    target_fixture="setup",
)
def row_cleared_then_new() -> dict[str, Any]:
    return _setup(_page(before=_ROW, on_click=_clear(300) + _add(_ROW, 2500)))


@given(
    "a composer page with a hidden error row that adds a visible one after the click",
    target_fixture="setup",
)
def hidden_then_visible_row() -> dict[str, Any]:
    return _setup(_page(before=_HIDDEN_ROW, on_click=_add(_ROW, 300)))


@given("a composer page whose reply arrives as the error row appears", target_fixture="setup")
def reply_with_row() -> dict[str, Any]:
    return _setup(_page(on_click=_add(_ROW, 1000)), reply_ms=1000)


@given(
    "a composer page whose reply body is lost before the error row appears",
    target_fixture="setup",
)
def lost_body_then_row() -> dict[str, Any]:
    return _setup(_page(on_click=_add(_ROW, 1500)), lost_ms=300)


@given("a composer page that closes after the submit click", target_fixture="setup")
def page_closes() -> dict[str, Any]:
    return _setup(_page(), close=True)


@given("a composer page that shows no error row", target_fixture="setup")
def no_row() -> dict[str, Any]:
    return _setup(_page())


async def _open(pw: Any, html: str) -> tuple[Any, Any]:
    browser = await pw.chromium.launch(headless=True)
    page = await browser.new_page()

    async def serve(route: Route) -> None:
        await route.fulfill(body=html, content_type="text/html")

    await page.route("**/*", serve)
    await page.goto(_ORIGIN)
    return browser, page


@when(
    parsers.parse("the run waits for a reply with a {budget:d} second budget"),
    target_fixture="outcome",
)
def wait_for_reply(setup: dict[str, Any], budget: int) -> dict[str, Any]:
    async def drive() -> dict[str, Any]:
        async with async_playwright() as pw:
            browser, page = await _open(pw, setup["html"])
            try:
                loop = asyncio.get_running_loop()
                result: asyncio.Future[Any] = loop.create_future()
                body_lost: asyncio.Future[Any] = loop.create_future()
                route_error: asyncio.Future[Any] = loop.create_future()
                submit_left = asyncio.Event()
                error: GFlowError | None = None
                started = time.monotonic()
                if setup["reply_ms"] is not None:
                    loop.call_later(setup["reply_ms"] / 1000, result.set_result, "reply")
                if setup["lost_ms"] is not None:
                    loop.call_later(setup["lost_ms"] / 1000, body_lost.set_result, None)
                try:
                    async with _closed_or_composer_error(page) as closed:
                        await page.click("#submit")
                        if setup["close"]:
                            loop.call_later(0.3, lambda: asyncio.ensure_future(page.close()))
                        await _wait_for_outcome(
                            {result, body_lost, closed}, route_error, submit_left, budget
                        )
                        if body_lost.done():  # the image path's recovery runs here
                            await asyncio.sleep(2.0)
                        await _raise_if_ended(
                            route_error,
                            _NoVerdicts(),  # pyright: ignore[reportArgumentType]
                            submit_left,
                            closed,
                            (result,),
                            replied=(body_lost,),
                        )
                except GFlowError as exc:
                    error = exc
                return {
                    "elapsed": time.monotonic() - started,
                    "error": error,
                    "reply": result.result() if result.done() else None,
                }
            finally:
                await browser.close()

    return asyncio.run(drive())


@when("the run is cancelled while it waits for a reply", target_fixture="outcome")
def cancel_while_waiting(setup: dict[str, Any]) -> dict[str, Any]:
    async def drive() -> dict[str, Any]:
        async with async_playwright() as pw:
            browser, page = await _open(pw, setup["html"])
            try:
                loop = asyncio.get_running_loop()
                result: asyncio.Future[Any] = loop.create_future()

                async def run() -> None:
                    async with _closed_or_composer_error(page) as closed:
                        await page.click("#submit")
                        await asyncio.wait({result, closed})

                before = asyncio.all_tasks()
                task = loop.create_task(run())
                await asyncio.sleep(1.5)  # the watch has polled at least once
                task.cancel()
                done, _ = await asyncio.wait({task})
                left = [t for t in asyncio.all_tasks() - before if t is not task and not t.done()]
                return {"cancelled": task.cancelled(), "left": len(left), "done": len(done)}
            finally:
                await browser.close()

    return asyncio.run(drive())


@then(parsers.parse("the wait ends within {seconds:d} seconds"))
def ends_early(outcome: dict[str, Any], seconds: int) -> None:
    assert outcome["elapsed"] < seconds


@then("the wait sits out its budget")
def sits_out(outcome: dict[str, Any]) -> None:
    assert outcome["elapsed"] >= 2.9
    assert outcome["error"] is None


@then("the run is reported as possibly billed, to reconcile, with the composer error")
def composer_error(outcome: dict[str, Any]) -> None:
    error = outcome["error"]
    assert error is not None
    assert (error.charged, error.next_action, error.retryable) == ("maybe", "reconcile", False)
    assert "composer showed an error" in error.detail


@then("the run returns the reply")
def kept_reply(outcome: dict[str, Any]) -> None:
    assert outcome["error"] is None
    assert outcome["reply"] == "reply"


@then("the run is not ended by the composer error")
def not_ended_by_row(outcome: dict[str, Any]) -> None:
    assert outcome["error"] is None


@then("the run is reported as a closed page")
def closed_page(outcome: dict[str, Any]) -> None:
    error = outcome["error"]
    assert error is not None
    assert "page closed" in error.detail


@then("the cancellation propagates and no watch task is left running")
def cancelled_cleanly(outcome: dict[str, Any]) -> None:
    assert outcome["cancelled"] is True
    assert outcome["left"] == 0
