"""E2E for #1866: the browser transport's New-project sweep closes the bonus-credit promo.

Binds ``tests/features/promo_dialog_new_project.feature`` (``@e2e @e2e_auth``) — see
``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why an e2e.** The defect is a click that a covering element takes. Only a real browser
computes which element is at the click point; a mocked page cannot express it.

**Cost: zero.** Every Flow origin is served by Playwright route interception, the same
harness as ``test_landing_state_diagnosis_bdd.py``. The HTML reproduces the measured
promo structure (spike 2026-11-27-out-of-credits-state.md): a full-page
``g1-promo-dialog-backdrop`` and ``flow-g1-promo-dialog`` with ``button.close-button``
and ``button.claim-button``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from playwright.async_api import Route, async_playwright
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.transports import _ui_navigation
from gflow_cli.api.transports.ui_automation import UiAutomationTransport

scenarios("../features/promo_dialog_new_project.feature")

GALLERY = "https://flow.google.com/"

# The New-project control carries the `add` ligature, as measured on flow.google.com
# (NEW_PROJECT_SELECTORS, Tier 1). It opens the project client-side, so the flags the
# promo buttons set survive into the assertions.
_GALLERY_HTML = """<!doctype html><html><body>
<button id="new" onclick="history.pushState({}, '', '/project/e2e-promo-project')">
  <i class="google-symbols">add</i>New project</button>
<div class="cdk-overlay-container">
  <div class="cdk-overlay-backdrop g1-promo-dialog-backdrop"
       style="position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.3)"></div>
  <div class="cdk-overlay-pane flow-g1-promo-dialog-panel"
       style="position:fixed;top:30%;left:30%;z-index:1001;background:#fff">
    <mat-dialog-container role="dialog"><flow-g1-promo-dialog>
      <button class="close-button"
              onclick="window.__closed=true;document.querySelector('.cdk-overlay-container').remove()">
        <mat-icon>close</mat-icon></button>
      <button class="no-thanks-button" onclick="window.__declined=true">No thanks</button>
      <button class="claim-button" onclick="window.__claimed=true">Claim</button>
      <a class="dialog-terms-link" href="https://flow.google.com/credits-terms">Terms</a>
    </flow-g1-promo-dialog></mat-dialog-container>
  </div>
</div>
</body></html>"""


@pytest.fixture
def world() -> dict[str, Any]:
    return {}


@pytest.fixture(autouse=True)
def _short_probe_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """The page is static, so a selector that misses at 5 s misses at 250 ms."""
    monkeypatch.setattr(_ui_navigation, "_NEW_PROJECT_PROBE_TIMEOUT_MS", 250)


async def _enter(html: str) -> dict[str, Any]:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await (await browser.new_context()).new_page()

            async def _handler(route: Route) -> None:
                await route.fulfill(status=200, content_type="text/html", body=html)

            await page.route("https://flow.google.com/**", _handler)
            await page.goto(GALLERY, wait_until="domcontentloaded")
            error: BaseException | None = None
            try:
                await UiAutomationTransport()._enter_editor(page)  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001 - the failure IS the assertion
                error = exc
            flags = await page.evaluate(
                "() => ({closed: !!window.__closed, claimed: !!window.__claimed,"
                " declined: !!window.__declined})"
            )
            return {"error": error, "url": page.url, **flags}
        finally:
            await browser.close()


@given("a real browser whose Flow requests are served locally, spending nothing")
def _harness(world: dict[str, Any]) -> None:
    world["html"] = None


@given("the Flow gallery shows the bonus-credit promo over the New project button")
def _promo(world: dict[str, Any]) -> None:
    world["html"] = _GALLERY_HTML


@when("the browser transport enters a new project")
def _run(world: dict[str, Any]) -> None:
    world.update(asyncio.run(_enter(world["html"])))


@then("the editor opens on a new project")
def _opened(world: dict[str, Any]) -> None:
    assert world["error"] is None, world["error"]
    assert "/project/e2e-promo-project" in world["url"]


@then("the promo was closed through its close control, never its claim button")
def _closed(world: dict[str, Any]) -> None:
    assert world["closed"] is True
    assert world["claimed"] is False
    assert world["declined"] is False
