"""E2E for #1933: Flow's late changelog dialog no longer takes the upload chooser click.

Binds ``tests/features/changelog_dialog_upload.feature`` (``@e2e @e2e_auth``) — see
``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why an e2e.** The defect is a click that a covering backdrop takes. Only a real browser
computes which element is at the click point, and only Playwright runs a locator handler
before an action; a mocked page expresses neither.

**Cost: zero.** The first scenario serves every Flow origin locally. The second opens a
real project on ``GFLOW_CLI_E2E_PROFILE`` (``GFLOW_CLI_E2E_PROJECT`` names it) and injects
the measured dialog, because Flow shows the real one once per account per release. Both
stop at the file chooser: nothing is uploaded.

The markup reproduces the measured structure (``scripts/dev/spike_1933_changelog_dialog.py``,
2026-12-08): a CDK backdrop and ``mat-dialog-container#changelog-dialog`` holding a
changelog iframe and two buttons, the second carrying ``cdkfocusinitial``.
"""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, Any

import pytest
from playwright.async_api import Route, async_playwright
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.transports._mc_common import _open_upload_chooser
from gflow_cli.api.transports._mc_editor_gate import EditorGateMixin
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.transports.ui_automation import UiAutomationTransport

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.async_api import Page

scenarios("../features/changelog_dialog_upload.feature")

PROJECT_URL = "https://flow.google.com/project/e2e-changelog-dialog"

#: The toolbar Add media button and the menu it opens, in the shape `_open_upload_chooser`
#: drives: an `add` ligature outside the prompt box, then an `upload` menu item in a CDK
#: overlay pane that opens a file input.
_EDITOR_HTML = """<!doctype html><html><body>
<button id="add" style="position:absolute;top:400px;left:40px"><mat-icon>add</mat-icon></button>
<input type="file" id="file" style="display:none">
<script>
document.getElementById('add').addEventListener('click', () => {
  const pane = document.createElement('div');
  pane.className = 'cdk-overlay-pane';
  pane.innerHTML = "<div role='menuitem'><mat-icon>upload</mat-icon>Upload</div>";
  pane.firstChild.addEventListener('click', () => document.getElementById('file').click());
  document.body.appendChild(pane);
});
</script></body></html>"""

#: The measured dialog. Its first button records a click instead of leaving the page, so
#: a wrong click is an assertion rather than a navigation. Built with createElement:
#: flow.google.com enforces Trusted Types, which refuses an innerHTML assignment.
_CHANGELOG_JS = """() => {
  const el = (tag, attrs, parent, text) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text) e.textContent = text;
    parent.appendChild(e);
    return e;
  };
  const c = el('div', {class: 'cdk-overlay-container',
                       style: 'position:fixed;inset:0;z-index:100000'}, document.body);
  el('div', {class: 'cdk-overlay-backdrop cdk-overlay-backdrop-showing',
             style: 'position:fixed;inset:0;background:rgba(0,0,0,.5)'}, c);
  const pane = el('div', {class: 'cdk-overlay-pane mat-mdc-dialog-panel',
                          style: 'position:fixed;top:72px;left:320px;width:640px'}, c);
  const d = el('mat-dialog-container', {id: 'changelog-dialog', role: 'dialog',
                                        'aria-modal': 'false', style: 'display:block'}, pane);
  el('iframe', {src: 'about:blank'}, d);
  el('button', {'flow-button': ''}, d, 'View all changelogs')
    .addEventListener('click', () => { window.__viewAll = true; });
  el('button', {'flow-button': '', cdkfocusinitial: ''}, d, 'Get started')
    .addEventListener('click', () => { window.__started = true; c.remove(); });
}"""


@pytest.fixture
def world() -> dict[str, Any]:
    return {}


async def _upload_through(page: Page) -> dict[str, Any]:
    """Open the dialog over the page, then the chooser; report what happened."""
    await page.evaluate(_CHANGELOG_JS)
    # is_visible, not wait_for: an action-like wait would run the guard and close it here.
    assert await page.locator("#changelog-dialog").is_visible()
    error: BaseException | None = None
    chooser = None
    try:
        chooser = await _open_upload_chooser(page)
    except Exception as exc:  # noqa: BLE001 - the failure IS the assertion
        error = exc
    flags = await page.evaluate(
        "() => ({started: !!window.__started, viewAll: !!window.__viewAll})"
    )
    return {"error": error, "chooser": chooser is not None, "url": page.url, **flags}


async def _served_locally() -> dict[str, Any]:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await (await browser.new_context()).new_page()

            async def _handler(route: Route) -> None:
                await route.fulfill(status=200, content_type="text/html", body=_EDITOR_HTML)

            await page.route("https://flow.google.com/**", _handler)
            await page.goto(PROJECT_URL, wait_until="domcontentloaded")
            await EditorGateMixin._dismiss_dialog(page)  # noqa: SLF001 - the gate's own step
            return await _upload_through(page)
        finally:
            await browser.close()


async def _on_real_project(profile_dir: Path, project: str) -> dict[str, Any]:
    transport = UiAutomationTransport()
    try:
        await transport.setup(profile_dir)
        page = transport._page  # noqa: SLF001 - the e2e drives the live page
        assert page is not None
        await MigratedComposer().ensure_editor(page, project, timeout_s=45.0)
        return await _upload_through(page)
    finally:
        await transport.teardown()


@given("a real browser whose Flow requests are served locally, spending nothing")
def _harness(world: dict[str, Any]) -> None:
    world["run"] = _served_locally


@given("a real Flow project page on the e2e profile, past the editor gate")
def _real(world: dict[str, Any], e2e_profile_dir: Path) -> None:
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project:
        pytest.skip("GFLOW_CLI_E2E_PROJECT must name an existing project on the e2e profile")
    world["run"] = lambda: _on_real_project(e2e_profile_dir, project)


@given("the changelog dialog opens over the Add media button")
def _dialog(world: dict[str, Any]) -> None:
    world["dialog"] = True  # `_upload_through` opens it after the gate, before the click


@when("the composer opens the upload chooser")
def _open(world: dict[str, Any]) -> None:
    world.update(asyncio.run(world["run"]()))


@then("a file chooser opens")
def _chooser(world: dict[str, Any]) -> None:
    assert world["error"] is None, world["error"]
    assert world["chooser"] is True


@then("the changelog was dismissed through its initial-focus button only")
def _dismissed(world: dict[str, Any]) -> None:
    assert world["started"] is True
    assert world["viewAll"] is False
    assert "/changelogs" not in world["url"]
