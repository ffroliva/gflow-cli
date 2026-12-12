"""Real-Chromium BDD e2e for #1928: navigation timeouts and network aborts are typed.

Binds ``tests/features/engine_timeout_typing.feature`` (``@e2e @e2e_auth``).
Runs entirely offline against Playwright route interception in headless Chromium ($0 cost).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from playwright.async_api import Route, async_playwright
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.transports import _mc_page_guards
from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.errors import FlowAppError, NetworkError, TransportTimeoutError, is_retryable
from gflow_cli.json_output import exit_code_for

scenarios("../features/engine_timeout_typing.feature")

_PID = "57c099ee-a5d6-4e2d-83c9-0346f9644b09"
_PROJECT_URL = f"https://flow.google.com/project/{_PID}"


async def _run_browser_case(handler: Any, fn: Any) -> Any:
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()
        await page.route("https://flow.google.com/**", handler)
        try:
            return await fn(page)
        finally:
            await context.close()
            await browser.close()


@pytest.fixture
def ctx() -> dict[str, Any]:
    return {}


@given("a headless Chromium browser where flow.google.com navigation stalls past the timeout")
def given_stalling_navigation(ctx: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_mc_page_guards, "MIGRATED_NAV_TIMEOUT_MS", 150)

    async def stall(route: Route) -> None:
        # Hold the document request past the shortened navigation deadline without answering.
        await asyncio.sleep(0.5)
        try:
            await route.abort("timedout")
        except Exception:  # noqa: BLE001 - context may close right after TimeoutError
            pass

    ctx["handler"] = stall


@given(
    "a headless Chromium browser where flow.google.com navigation aborts with internetdisconnected"
)
def given_disconnected_navigation(ctx: dict[str, Any]) -> None:
    async def abort_offline(route: Route) -> None:
        await route.abort("internetdisconnected")

    ctx["handler"] = abort_offline


@given("a headless Chromium browser where navigating to a project redirects to /about and stalls")
def given_about_redirect_stall(ctx: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_mc_page_guards, "MIGRATED_NAV_TIMEOUT_MS", 500)

    async def slow_subresource_after_about(route: Route) -> None:
        if route.request.url == _PROJECT_URL:
            await route.fulfill(
                status=200,
                content_type="text/html",
                body=(
                    "<!doctype html><html><script>"
                    'window.location.replace("https://flow.google.com/about");'
                    "</script></html>"
                ),
            )
            return
        if route.request.url == "https://flow.google.com/about":
            await route.fulfill(
                status=200,
                content_type="text/html",
                body=(
                    "<!doctype html><html><head>"
                    '<script src="https://flow.google.com/slow-about.js"></script>'
                    "</head><body>Welcome</body></html>"
                ),
            )
            return
        if route.request.url == "https://flow.google.com/slow-about.js":
            # Delay DOMContentLoaded past 500 ms after Chromium already committed /about URL.
            await asyncio.sleep(1.5)
            try:
                await route.abort("timedout")
            except Exception:  # noqa: BLE001
                pass
            return
        await route.abort()

    ctx["handler"] = slow_subresource_after_about


@when("migrated_composer.rename_project and MigratedComposer.ensure_editor navigate to a project")
def when_rename_and_ensure_editor_timeout(ctx: dict[str, Any]) -> None:
    async def run() -> tuple[BaseException | None, BaseException | None]:
        rename_exc: BaseException | None = None
        editor_exc: BaseException | None = None

        async def do_rename(page: Any) -> None:
            nonlocal rename_exc
            try:
                await mc.rename_project(page, _PID, "new title")
            except BaseException as exc:  # noqa: BLE001
                rename_exc = exc

        async def do_editor(page: Any) -> None:
            nonlocal editor_exc
            try:
                await mc.MigratedComposer().ensure_editor(page, _PID)
            except BaseException as exc:  # noqa: BLE001
                editor_exc = exc

        await _run_browser_case(ctx["handler"], do_rename)
        await _run_browser_case(ctx["handler"], do_editor)
        return rename_exc, editor_exc

    ctx["rename_exc"], ctx["editor_exc"] = asyncio.run(run())


@then('both raise TransportTimeoutError with charged="no" and exit code 9')
def then_both_are_transport_timeout(ctx: dict[str, Any]) -> None:
    for exc in (ctx["rename_exc"], ctx["editor_exc"]):
        assert isinstance(exc, TransportTimeoutError)
        assert exc.charged == "no"
        assert exit_code_for(exc) == 9
        assert is_retryable(exc)


@when("migrated_composer.create_project opens the projects page")
def when_create_project_disconnected(ctx: dict[str, Any]) -> None:
    async def run() -> BaseException | None:
        captured: BaseException | None = None

        async def do_create(page: Any) -> None:
            nonlocal captured
            try:
                await mc.create_project(page, "new title")
            except BaseException as exc:  # noqa: BLE001
                captured = exc

        await _run_browser_case(ctx["handler"], do_create)
        return captured

    ctx["create_exc"] = asyncio.run(run())


@then('it raises NetworkError with charged="no", retryable=True, and exit code 6')
def then_create_is_network_error(ctx: dict[str, Any]) -> None:
    exc = ctx["create_exc"]
    assert isinstance(exc, NetworkError)
    assert exc.charged == "no"
    assert exit_code_for(exc) == 6
    assert is_retryable(exc)


@when("migrated_composer.rename_project navigates to that project")
def when_rename_redirects_to_about_and_stalls(ctx: dict[str, Any]) -> None:
    async def run() -> BaseException | None:
        captured: BaseException | None = None

        async def do_rename(page: Any) -> None:
            nonlocal captured
            try:
                await mc.rename_project(page, _PID, "new title")
            except BaseException as exc:  # noqa: BLE001
                captured = exc

        await _run_browser_case(ctx["handler"], do_rename)
        return captured

    ctx["about_exc"] = asyncio.run(run())


@then('it raises FlowAppError with next_action="reauth" rather than TransportTimeoutError')
def then_about_landing_beats_timeout(ctx: dict[str, Any]) -> None:
    exc = ctx["about_exc"]
    assert isinstance(exc, FlowAppError)
    assert not isinstance(exc, TransportTimeoutError)
    assert exc.next_action == "reauth"
