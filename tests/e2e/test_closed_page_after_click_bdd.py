"""E2E for a page closed after the submit click (#1761).

Binds ``tests/features/closed_page_after_click_e2e.feature``; its ``@e2e`` tags become
pytest markers, see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why a real browser.** What a closed page looks like to the driver is Playwright's call,
not ours: measured here, a click whose handler closes the page returns normally, and only
the page's ``close`` event says the page is gone. A fake page raises whatever the test put
in it, so only a real one shows which path the observer takes.

**Cost: zero.** The composer is a local page set with ``set_content``; its submit button
closes the page through an exposed binding. No Google, no profile, no Flow request, no
credits, and no second submit.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from playwright.async_api import async_playwright
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api._flow_session import _is_target_closed  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.errors import EXIT_CODE_MAP, BrowserSessionClosedError, GFlowError

scenarios("../features/closed_page_after_click_e2e.feature")

_HTML = """<!doctype html><html><body>
  <div contenteditable="true" role="textbox"></div>
  <button id="submit"><mat-icon>arrow_forward</mat-icon></button>
  <script>
    document.getElementById('submit').addEventListener('click', () => window.closePage());
  </script></body></html>"""

#: The observers' reply budget is 60 s (video) and 180 s (image); a run that waited it out
#: instead of seeing the close would fail the step's assertion.
_FAST_S = 20.0


async def _drive(world: dict[str, Any]) -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()

            async def close_page(_source: object) -> None:
                world["clicks"] += 1
                await page.close()

            await page.expose_binding("closePage", close_page)
            await page.set_content(_HTML)
            if world["closed_first"]:
                await page.close()
            composer = MigratedComposer()
            started = asyncio.get_running_loop().time()
            try:
                if world["kind"] == "video":
                    await composer.submit_and_observe(
                        page, poll_timeout_s=600.0, on_started=None, project_id=None
                    )
                else:
                    await composer.submit_images_and_observe(
                        page, GenerateImageRequest(prompt="a blue cup")
                    )
                world["error"] = None
            except BaseException as exc:  # noqa: BLE001 - the failure IS the assertion
                world["error"] = exc
            world["elapsed"] = asyncio.get_running_loop().time() - started
        finally:
            await browser.close()


@pytest.fixture
def world() -> dict[str, Any]:
    return {"clicks": 0, "closed_first": False}


@given("a composer page whose submit button closes the page")
def _closing_page(world: dict[str, Any]) -> None:
    world["closed_first"] = False


@given("a composer page that is already closed")
def _closed_page(world: dict[str, Any]) -> None:
    world["closed_first"] = True


@when("the driver submits a video")
def _submit_video(world: dict[str, Any]) -> None:
    world["kind"] = "video"
    asyncio.run(_drive(world))


@when("the driver submits an image")
def _submit_image(world: dict[str, Any]) -> None:
    world["kind"] = "image"
    asyncio.run(_drive(world))


@then("it fails with exit 9, charged maybe, not retryable, next action reconcile")
def _reconcile(world: dict[str, Any]) -> None:
    error = world["error"]
    assert isinstance(error, GFlowError), f"expected a gflow error, got {error!r}"
    assert not isinstance(error, BrowserSessionClosedError)
    assert EXIT_CODE_MAP[type(error)] == 9, type(error)
    emitted = error.to_problem_details()["next_action"]  # what every surface emits
    assert (error.charged, error.retryable, emitted) == ("maybe", False, "reconcile")
    assert "page closed after submit was clicked" in (error.detail or ""), error.detail
    assert world["elapsed"] < _FAST_S, f"the reply wait outlived the page: {world['elapsed']}"


@then("it fails with Playwright's closed-page error")
def _closed_error(world: dict[str, Any]) -> None:
    error = world["error"]
    # Not a gflow error: the session maps it to BrowserSessionClosedError (exit 15).
    assert not isinstance(error, GFlowError), f"expected the raw closed-page error, got {error!r}"
    assert error is not None and _is_target_closed(error), repr(error)


@then("submit was clicked once")
def _clicked_once(world: dict[str, Any]) -> None:
    assert world["clicks"] == 1, world["clicks"]


@then("submit was never clicked")
def _never_clicked(world: dict[str, Any]) -> None:
    assert world["clicks"] == 0, world["clicks"]
