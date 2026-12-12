"""E2E for untyped driver errors raised before a submit (#1968).

Binds ``tests/features/untyped_presubmit_charged_e2e.feature``; its ``@e2e`` tags become
pytest markers, see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why a real browser.** The claim rides on the exception object Playwright raises and on
the ``request`` events the submit watch listens to. A fake page supplies both from the test
itself, so only a real one shows that a driver timeout and a closed page carry it.

**Cost: zero.** Every URL is fulfilled by ``page.route``. No Google, no profile, no Flow
request, no credits.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Route, async_playwright
from pytest_bdd import given, parsers, scenarios, then, when
from structlog.testing import capture_logs

from gflow_cli._cli_helpers import run_with_handlers
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.transports.migrated_composer import MigratedComposer, SubmitWatch
from gflow_cli.errors import BrowserSessionClosedError, nothing_submitted
from gflow_cli.mcp.tools import _masked_unexpected_dict  # pyright: ignore[reportPrivateUsage]
from gflow_cli.worker.daemon import _error_payload_for  # pyright: ignore[reportPrivateUsage]

scenarios("../features/untyped_presubmit_charged_e2e.feature")

_ORIGIN = "https://composer.test/"
_SUBMIT = "/data/batchexecute?rpcids=ogiZ0b"


async def _submit_an_image(page: Any) -> None:
    """The real image submit gate, then the wrapper every image generation raises through."""
    try:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )
    except Exception as exc:
        session = SimpleNamespace(_capture_incident=AsyncMock())
        await FlowApiClient._raise_with_incident(  # pyright: ignore[reportPrivateUsage]
            session,  # pyright: ignore[reportArgumentType]
            exc,
            phase="image_generation",
        )


async def _drive(world: dict[str, Any]) -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()

            async def serve(route: Route) -> None:
                await route.fulfill(content_type="text/html", body="<p>composer</p>")

            await page.route("**/*", serve)
            await page.goto(_ORIGIN)
            if world["closed"]:
                await page.close()
            try:
                if world["action"] == "image":
                    await _submit_an_image(page)
                else:
                    with SubmitWatch(page) as watch, nothing_submitted(sent=watch.seen):
                        if world["action"] == "stray":
                            await page.evaluate(
                                "url => fetch(url, {method: 'POST', body: 'f.req='})", _SUBMIT
                            )
                        await page.click("#missing", timeout=500)
            except Exception as exc:  # noqa: BLE001 - the failure IS the assertion
                world["error"] = exc
        finally:
            await browser.close()


@pytest.fixture
def world() -> dict[str, Any]:
    return {"closed": False, "error": None}


@given("a composer page served locally")
def _local_page() -> None:
    """``_drive`` serves it."""


@given("the page is closed")
def _closed(world: dict[str, Any]) -> None:
    world["closed"] = True


@when("a click times out in a pre-submit region")
def _click(world: dict[str, Any]) -> None:
    world["action"] = "click"
    asyncio.run(_drive(world))


@when("the page sends a submit request and then a click times out in a pre-submit region")
def _stray(world: dict[str, Any]) -> None:
    world["action"] = "stray"
    asyncio.run(_drive(world))


@when("the driver submits an image")
def _submit_image(world: dict[str, Any]) -> None:
    world["action"] = "image"
    asyncio.run(_drive(world))


def _cli_envelope(error: Exception, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    """What ``--json`` prints for *error* at the real CLI boundary."""

    async def reraise() -> None:
        raise error

    capsys.readouterr()
    with capture_logs(), pytest.raises(SystemExit):
        run_with_handlers(reraise, cli_command="image t2i", as_json=True)
    return json.loads(capsys.readouterr().out)["error"]


@then(
    parsers.parse("every error envelope reads charged {charged}, next action none, not retryable")
)
def _envelopes(world: dict[str, Any], charged: str, capsys: pytest.CaptureFixture[str]) -> None:
    error = world["error"]
    assert error is not None, "the drive raised nothing"
    envelopes = {
        "cli": _cli_envelope(error, capsys),
        "mcp": _masked_unexpected_dict(error),
        "worker": _error_payload_for(error),
    }
    for name, body in envelopes.items():
        got = (body["charged"], body["next_action"], body["retryable"])
        assert got == (charged, "none", False), f"{name} ({type(error).__name__}): {got}"


@then("it reads as a closed browser: charged no, next action retry")
def _closed_browser(world: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    error = world["error"]
    assert isinstance(error, BrowserSessionClosedError), repr(error)
    body = _cli_envelope(error, capsys)
    assert (body["charged"], body["next_action"], body["retryable"]) == ("no", "retry", True), body
