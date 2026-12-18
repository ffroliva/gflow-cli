"""E2E for the reply wait ending on the agent composer's error row (#2168).

Binds ``tests/features/agent_composer_error_row_e2e.feature``; its ``@e2e`` tags become
pytest markers, see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why a real browser.** The wait reads the row's visibility from the page while it waits for
a reply; a fake page would answer whatever the test told it to.

**Cost: zero.** The page is fulfilled by ``page.route``. No Google, no profile, no Flow
request, no credits. The page reproduces the row's structure as Flow rendered it on
2026-12-18: a ``flow-agent-response-header`` inside ``flow-creative-agent-prompt-box`` with a
``report`` icon carrying the ``error-icon`` class, the message and a retry button.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from playwright.async_api import Route, async_playwright
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.api.transports._mc_submit_observe import (
    _closed_after_click,  # pyright: ignore[reportPrivateUsage]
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


def _page(*, row_before: bool, row_after_click: bool) -> str:
    shown = _ROW if row_before else ""
    show_later = json.dumps(_ROW if row_after_click else "")
    return (
        "<flow-creative-agent-prompt-box><div id='card'>"
        f"{shown}</div><button id='submit'>Send</button>"
        "</flow-creative-agent-prompt-box><script>"
        f"const later = {show_later};"
        "document.getElementById('submit').onclick = () => { if (later) setTimeout("
        "() => { document.getElementById('card').innerHTML = later; }, 300); };"
        "</script>"
    )


class _NoVerdicts:  # the one call _raise_if_ended makes on the tracker
    async def raise_unguarded(self, **_: Any) -> None:
        return None


@given("a composer page that shows its error row after the submit click", target_fixture="setup")
def row_after_click() -> dict[str, Any]:
    return {"html": _page(row_before=False, row_after_click=True), "close": False}


@given("a composer page that already shows an error row before the click", target_fixture="setup")
def row_before_click() -> dict[str, Any]:
    return {"html": _page(row_before=True, row_after_click=False), "close": False}


@given("a composer page that closes after the submit click", target_fixture="setup")
def page_closes() -> dict[str, Any]:
    return {"html": _page(row_before=False, row_after_click=False), "close": True}


@when(
    parsers.parse("the run waits for a reply with a {budget:d} second budget"),
    target_fixture="outcome",
)
def wait_for_reply(setup: dict[str, Any], budget: int) -> dict[str, Any]:
    async def drive() -> dict[str, Any]:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page()

                async def serve(route: Route) -> None:
                    await route.fulfill(body=setup["html"], content_type="text/html")

                await page.route("**/*", serve)
                await page.goto(_ORIGIN)
                loop = asyncio.get_running_loop()
                result: asyncio.Future[Any] = loop.create_future()
                route_error: asyncio.Future[Any] = loop.create_future()
                submit_left = asyncio.Event()
                error: GFlowError | None = None
                started = time.monotonic()
                try:
                    with _closed_after_click(page) as closed:
                        await page.click("#submit")
                        if setup["close"]:
                            loop.call_later(0.3, lambda: asyncio.ensure_future(page.close()))
                        await _wait_for_outcome({result, closed}, route_error, submit_left, budget)
                        await _raise_if_ended(
                            route_error,
                            _NoVerdicts(),  # pyright: ignore[reportArgumentType]
                            submit_left,
                            closed,
                            (result,),
                        )
                except GFlowError as exc:
                    error = exc
                return {"elapsed": time.monotonic() - started, "error": error}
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
    assert "composer reported an error" in error.detail


@then("the run is reported as a closed page")
def closed_page(outcome: dict[str, Any]) -> None:
    error = outcome["error"]
    assert error is not None
    assert "page closed" in error.detail
