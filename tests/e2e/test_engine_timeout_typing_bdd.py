"""Real-Chromium BDD e2e for #1928: navigation timeouts and network aborts are typed.

Binds ``tests/features/engine_timeout_typing.feature`` (``@e2e @e2e_auth``).
Runs entirely offline against Playwright route interception in headless Chromium ($0 cost).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Route, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.transports import _mc_page_guards
from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.api.transports.ui_automation_video import VideoGenerationMixin
from gflow_cli.config import reset_settings
from gflow_cli.errors import (
    FlowAppError,
    NetworkError,
    ReferenceNotFoundError,
    TransportTimeoutError,
    is_retryable,
)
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


@given("a Chromium frame picker with no matching name and a file at the screenshot output path")
def given_missing_frame_and_blocked_screenshot(
    ctx: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_INCIDENT_CAPTURE", "true")
    reset_settings()
    out_dir = tmp_path / "not-a-directory"
    out_dir.write_text("keep this file")
    ctx["out_dir"] = out_dir

    async def picker(route: Route) -> None:
        await route.fulfill(
            status=200,
            content_type="text/html",
            body=(
                '<!doctype html><html><body><div type="button" aria-haspopup="dialog">'
                'Start frame</div><div role="dialog"><input id="add-menu-input">'
                '<div role="option">a beach at dusk</div></div></body></html>'
            ),
        )

    ctx["handler"] = picker


@when("the remote frame attachment waits for the missing name in that picker")
def when_missing_remote_frame(ctx: dict[str, Any]) -> None:
    async def attach(page: Any) -> None:
        await page.goto(_PROJECT_URL)
        try:
            await VideoGenerationMixin._attach_remote_frame(  # noqa: SLF001
                page, 0, "Start", "beach", out_dir=ctx["out_dir"]
            )
        except Exception as exc:  # noqa: BLE001 - inspect the real browser failure
            ctx["frame_exc"] = exc

    asyncio.run(_run_browser_case(ctx["handler"], attach))


@then("ReferenceNotFoundError preserves the Chromium timeout without a screenshot path")
def then_missing_frame_survives_screenshot_failure(ctx: dict[str, Any]) -> None:
    exc = ctx["frame_exc"]
    assert isinstance(exc, ReferenceNotFoundError)
    assert isinstance(exc.__cause__, PlaywrightTimeoutError)
    assert "'beach'" in str(exc)
    assert "a beach at dusk" in str(exc)
    assert "Screenshot:" not in str(exc)
    assert exc.charged == "no"
    assert exc.next_action == "fix_input"
    assert ctx["out_dir"].read_text() == "keep this file"
