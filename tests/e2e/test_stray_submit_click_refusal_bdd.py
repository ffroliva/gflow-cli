"""E2E for the submit step's refusal after a stray submit (#2018).

Binds ``tests/features/stray_submit_click_refusal_e2e.feature``; its ``@e2e`` tags become
pytest markers, see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why a real browser.** The refusal rides on the ``request`` events the submit watch hears
from the page. A fake page fires them from the test itself, so only a real one shows that a
submit the page sends on its own reaches the watch before gflow's click.

**Cost: zero.** Every URL is fulfilled by ``page.route``. No Google, no profile, no Flow
request, no credits.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from playwright.async_api import Route, async_playwright
from pytest_bdd import given, parsers, scenarios, then, when
from structlog.testing import capture_logs

from gflow_cli._cli_helpers import run_with_handlers
from gflow_cli.api.transports._mc_submit_observe import (
    _closed_after_click,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api.transports.migrated_composer import SubmitWatch
from gflow_cli.errors import GFlowError
from gflow_cli.mcp.tools import _gflow_error_dict  # pyright: ignore[reportPrivateUsage]
from gflow_cli.worker.daemon import error_payload_for

scenarios("../features/stray_submit_click_refusal_e2e.feature")

_ORIGIN = "https://composer.test/"
_SUBMIT = "/data/batchexecute?rpcids=ogiZ0b"
#: A classic page fetches records with bOKtO as well (#2152): that is not a submit.
_RECORD_FETCH = "/data/batchexecute?rpcids=bOKtO"
_PAGE = "<button id='create' onclick='window.__clicks = (window.__clicks || 0) + 1'>Create</button>"


async def _drive(world: dict[str, Any]) -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()

            async def serve(route: Route) -> None:
                await route.fulfill(content_type="text/html", body=_PAGE)

            await page.route("**/*", serve)
            await page.goto(_ORIGIN)
            with SubmitWatch(page) as watch:
                if world["stray"]:
                    await page.evaluate(
                        "url => fetch(url, {method: 'POST', body: 'f.req='})", world["stray"]
                    )
            try:
                with (
                    watch,
                    _closed_after_click(
                        page, lambda: watch.close_before_click(direct_command=False)
                    ),
                ):
                    await page.click("#create")
            except Exception as exc:  # noqa: BLE001 - the failure IS the assertion
                world["error"] = exc
            world["clicks"] = await page.evaluate("window.__clicks || 0")
        finally:
            await browser.close()


@pytest.fixture
def world() -> dict[str, Any]:
    return {"stray": None, "error": None}


@given("a composer page served locally")
def _local_page() -> None:
    """``_drive`` serves it."""


@when("the page sends a submit request while the prompt is composed")
def _stray(world: dict[str, Any]) -> None:
    world["stray"] = _SUBMIT


@when("the page fetches a record while the prompt is composed")
def _record_fetch(world: dict[str, Any]) -> None:
    world["stray"] = _RECORD_FETCH


@when("the prompt is composed and the submit step clicks Create")
@when("the submit step clicks Create")
def _click(world: dict[str, Any]) -> None:
    asyncio.run(_drive(world))


@then("Create was clicked once")
def _clicked(world: dict[str, Any]) -> None:
    assert world["error"] is None, repr(world["error"])
    assert world["clicks"] == 1


@then("Create was not clicked")
def _not_clicked(world: dict[str, Any]) -> None:
    assert world["clicks"] == 0


def _cli_envelope(error: Exception, capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    """What ``--json`` prints for *error* at the real CLI boundary."""

    async def reraise() -> None:
        raise error

    capsys.readouterr()
    with capture_logs(), pytest.raises(SystemExit):
        run_with_handlers(reraise, cli_command="image t2i", as_json=True)
    return json.loads(capsys.readouterr().out)["error"]


@then(
    parsers.parse(
        "every error envelope reads charged {charged}, next action {action}, not retryable"
    )
)
def _envelopes(
    world: dict[str, Any], charged: str, action: str, capsys: pytest.CaptureFixture[str]
) -> None:
    error = world["error"]
    assert isinstance(error, GFlowError), repr(error)
    envelopes = {
        "cli": _cli_envelope(error, capsys),
        "mcp": _gflow_error_dict(error),
        "worker": error_payload_for(error),
    }
    for name, body in envelopes.items():
        got = (body["charged"], body["next_action"], body["retryable"])
        assert got == (charged, action, False), f"{name} ({type(error).__name__}): {got}"
