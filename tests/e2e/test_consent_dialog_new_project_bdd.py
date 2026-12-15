"""E2E: the migrated create path clears Flow's consent dialog before clicking New project.

Binds ``tests/features/consent_dialog_new_project.feature`` (``@e2e @e2e_auth``) - see
``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why an e2e.** The gate is the browser's own scroll behaviour: Continue carries
``.mat-mdc-button-disabled`` until the notice's scroll region reaches its
``.scroll-end-target``. A mocked page can only assert that we scrolled and clicked; a real
browser proves that scrolling is what enables the control, that the structural selectors
match the DOM Flow renders, and that the create request follows the dismissal.

**Cost: zero.** Every Flow origin is served by Playwright route interception, the same
harness as ``test_promo_dialog_new_project_bdd.py``. The HTML reproduces the measured
structure (2026-12-12): ``app-onboarding-dialog`` inside ``mat-dialog-container``; a
marketing step whose actions row holds a transparent "Sign out" and a primary "Next"; a
privacy step (``flow-privacy-policy-v1``) whose primary "Continue" enables only when the
scroll region reaches its end target; and the New project anchor in its measured shape.
The create RPC is answered locally with a real ``jHPbke`` frame.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from playwright.async_api import Route, async_playwright
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.transports import _ui_navigation, migrated_composer
from gflow_cli.api.transports.ui_automation import UiAutomationTransport

scenarios("../features/consent_dialog_new_project.feature")

GALLERY = "https://flow.google.com/"
PID = "11111111-2222-4333-8444-555555555555"
TITLE = "e2e consent project"
BATCH_URL = (
    "https://flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute"
    f"?rpcids={migrated_composer.CREATE_PROJECT_RPC}"
)


def _frame(rpcid: str, payload: Any) -> str:
    frame = [["wrb.fr", rpcid, json.dumps(payload), None, None, None, "generic"]]
    return ")]}'\n\n10\n" + json.dumps(frame) + "\n"


REPLY = _frame(migrated_composer.CREATE_PROJECT_RPC, [PID, [TITLE]])

# The notice as measured: the first actions button is a transparent "Sign out", the primary
# one is the forward control, and the privacy step's primary button is disabled until the
# notice is read to its end. ``enables_on_scroll`` decides whether that gate can open.
_NOTICE = """
<div class="cdk-overlay-container">
  <div class="cdk-overlay-backdrop cdk-overlay-dark-backdrop cdk-overlay-backdrop-showing"
       style="position:fixed;inset:0;z-index:1000;background:rgba(0,0,0,.3)"></div>
  <div class="cdk-overlay-pane"
       style="position:fixed;top:15%;left:25%;z-index:1001;background:#fff">
    <mat-dialog-container role="dialog"><app-onboarding-dialog>
      <mat-dialog-content id="content">
        <div id="marketing">
          <p>Experience and shape AI tools for creativity</p>
          <label><input type="checkbox" id="optin-mail" checked> Opt in to marketing emails</label>
          <label><input type="checkbox" id="optin-research"> Opt in to user research</label>
        </div>
        <div id="privacy" hidden>
          <flow-privacy-policy-v1>
            <div id="notice" style="height:120px;overflow-y:auto">
              <p style="margin:0">Review our privacy policy. Your data and Google Flow.</p>
              <p style="margin:0">This notice and our Privacy Policy describe how Google handles
                your data when you interact with Google Flow.</p>
              <p style="margin:0">By default, Google stores your prompts, uploads, projects,
                generated outputs and associated metadata until you delete them.</p>
              <p style="margin:0">To help with quality and improve our products, human reviewers
                read, annotate and process a sample of your data.</p>
              <p style="margin:0">Please do not submit confidential information or any data you
                would not want a reviewer to see.</p>
              <p style="margin:0">You can manage your activity in your Google account at any time,
                and deleting a project deletes what it holds.</p>
              <p style="margin:0">Using Google Flow is subject to the Google Terms of Service and
                the Generative AI Prohibited Use Policy.</p>
              <p style="margin:0">Questions about this notice can go to the Google privacy team
                through the address in the Privacy Policy.</p>
              <div class="scroll-end-target" style="height:1px"></div>
            </div>
          </flow-privacy-policy-v1>
        </div>
      </mat-dialog-content>
      <mat-dialog-actions>
        <button id="signout" class="mdc-button flow-button-transparent">Sign out</button>
        <button id="next"
                class="mdc-button mdc-button--unelevated flow-button-primary">Next</button>
        <button id="previous" class="mdc-button flow-button-transparent" hidden>Previous</button>
        <button id="continue"
                class="mdc-button mdc-button--unelevated flow-button-primary
                       mat-mdc-button-disabled" hidden>Continue</button>
      </mat-dialog-actions>
    </app-onboarding-dialog></mat-dialog-container>
  </div>
</div>
<script>
  window.__events = [];
  document.querySelector('#signout').addEventListener('click', () => {{
    window.__signedOut = true;
  }});
  for (const id of ['optin-mail', 'optin-research']) {{
    document.querySelector('#' + id).addEventListener('change', () => {{
      window.__optInChanges = (window.__optInChanges || 0) + 1;
    }});
  }}
  const transitionDelayMs = {transition_delay_ms};
  const schedule = (fn) => transitionDelayMs ? setTimeout(fn, transitionDelayMs) : fn();
  document.querySelector('#next').addEventListener('click', () => {{
    window.__events.push('notice:next');
    schedule(() => {{
      document.querySelector('#marketing').hidden = true;
      document.querySelector('#privacy').hidden = false;
      document.querySelector('#next').hidden = true;
      document.querySelector('#previous').hidden = false;
      document.querySelector('#continue').hidden = false;
    }});
  }});
  document.querySelector('#continue').addEventListener('click', () => {{
    window.__events.push('notice:continue');
    schedule(() => {{
      document.querySelector('.cdk-overlay-container').remove();
    }});
  }});
  if ({enables_on_scroll}) {{
    document.querySelector('#notice').addEventListener('scroll', function () {{
      if (this.scrollTop + this.clientHeight >= this.scrollHeight - 2) {{
        document.querySelector('#continue').classList.remove('mat-mdc-button-disabled');
      }}
    }});
  }}
</script>
"""

_PAGE = """<!doctype html><html><body>
<flow-projects-page>
  <button id="new"><mat-icon>add</mat-icon>New project</button>
</flow-projects-page>
{notice}
<script>
  document.querySelector('#new').addEventListener('click', async () => {{
    window.__events.push('create');
    const reply = await fetch('{batch}', {{method: 'POST', body: 'x'}});
    await reply.text();
    history.pushState({{}}, '', '/project/{pid}');
  }});
</script>
</body></html>"""


_REDESIGNED_HOME = """<!doctype html><html><body>
<aisandbox-root id="root"></aisandbox-root>
<template id="hydrated">
  <flow-home-page>
    <div role="tablist">
      <button id="quick-tab" role="tab" aria-selected="true">Quick flows</button>
      <button id="projects-tab" role="tab" aria-selected="false">
        <mat-icon>grid_view</mat-icon>Projects
      </button>
    </div>
    <div id="grid-slot"></div>
  </flow-home-page>
  {notice}
</template>
<script>
  window.__events = [];
  // Reproduce Angular hydration after domcontentloaded: home and consent mount together.
  setTimeout(() => {{
    const root = document.querySelector('#root');
    const tpl = document.querySelector('#hydrated');
    root.appendChild(tpl.content.cloneNode(true));
    document.querySelector('#projects-tab').addEventListener('click', () => {{
      window.__events.push('tab:projects');
      document.querySelector('#projects-tab').setAttribute('aria-selected', 'true');
      const slot = document.querySelector('#grid-slot');
      slot.innerHTML =
        '<flow-projects-grid>' +
        '<button id="new"><mat-icon>add</mat-icon>New project</button>' +
        '</flow-projects-grid>';
      document.querySelector('#new').addEventListener('click', async () => {{
        window.__events.push('create');
        const reply = await fetch('{batch}', {{method: 'POST', body: 'x'}});
        await reply.text();
        history.pushState({{}}, '', '/project/{pid}');
      }});
    }});
  }}, 80);
</script>
</body></html>"""


def _page_html(*, enables_on_scroll: bool, transition_delay_ms: int = 0) -> str:
    return _PAGE.format(
        notice=_NOTICE.format(
            enables_on_scroll="true" if enables_on_scroll else "false",
            transition_delay_ms=transition_delay_ms,
        ),
        batch=BATCH_URL,
        pid=PID,
    )


def _redesigned_home_html(*, enables_on_scroll: bool = True, transition_delay_ms: int = 0) -> str:
    return _REDESIGNED_HOME.format(
        notice=_NOTICE.format(
            enables_on_scroll="true" if enables_on_scroll else "false",
            transition_delay_ms=transition_delay_ms,
        ),
        batch=BATCH_URL,
        pid=PID,
    )


@pytest.fixture
def world() -> dict[str, Any]:
    return {}


async def _create(html: str) -> dict[str, Any]:
    """Run the real create path in a real browser, with the RPC answered locally."""
    create_requests: list[str] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await (await browser.new_context()).new_page()

            async def _handler(route: Route) -> None:
                if "batchexecute" in route.request.url:
                    create_requests.append(route.request.url)
                    await route.fulfill(status=200, content_type="text/plain", body=REPLY)
                else:
                    await route.fulfill(status=200, content_type="text/html", body=html)

            await page.route("https://flow.google.com/**", _handler)
            error: BaseException | None = None
            info = None
            try:
                info = await migrated_composer.create_project(page, TITLE, timeout_s=10)
            except BaseException as exc:  # noqa: BLE001 - the failure IS the assertion
                error = exc
            state = await page.evaluate(
                "() => ({events: window.__events || [], signedOut: !!window.__signedOut,"
                " optInChanges: window.__optInChanges || 0,"
                " notice: document.querySelectorAll('app-onboarding-dialog').length})"
            )
            return {
                "error": error,
                "project_id": getattr(info, "project_id", None),
                "create_requests": create_requests,
                **state,
            }
        finally:
            await browser.close()


async def _enter_browser_transport(html: str) -> dict[str, Any]:
    """Exercise the browser transport's gallery New-project sweep locally."""
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await (await browser.new_context()).new_page()

            async def _handler(route: Route) -> None:
                if "batchexecute" in route.request.url:
                    await route.fulfill(status=200, content_type="text/plain", body=REPLY)
                else:
                    await route.fulfill(status=200, content_type="text/html", body=html)

            await page.route("https://flow.google.com/**", _handler)
            await page.goto(GALLERY, wait_until="domcontentloaded")
            error: BaseException | None = None
            try:
                await UiAutomationTransport()._enter_editor(page)  # noqa: SLF001
            except BaseException as exc:  # noqa: BLE001 - the failure IS the assertion
                error = exc
            return {
                "error": error,
                **await page.evaluate(
                    "() => ({events: window.__events || [], signedOut: !!window.__signedOut,"
                    " optInChanges: window.__optInChanges || 0,"
                    " notice: document.querySelectorAll('app-onboarding-dialog').length})"
                ),
            }
        finally:
            await browser.close()


@given("a real browser whose Flow requests are served locally, spending nothing")
def _harness(world: dict[str, Any]) -> None:
    world["html"] = None


@given("the projects page serves the consent notice over the New project button")
def _two_step(world: dict[str, Any]) -> None:
    world["html"] = _page_html(enables_on_scroll=True)


@given("the projects page serves a slow-transitioning consent notice over the New project button")
def _slow_transition_two_step(world: dict[str, Any]) -> None:
    world["html"] = _page_html(enables_on_scroll=True, transition_delay_ms=300)


@given("the redesigned home hydrates with the consent notice over the projects tab")
def _redesigned_two_step(world: dict[str, Any]) -> None:
    world["html"] = _redesigned_home_html(enables_on_scroll=True)


@given("the projects page serves a notice that never enables over the New project button")
def _never_enables(world: dict[str, Any]) -> None:
    world["html"] = _page_html(enables_on_scroll=False)


@when("gflow creates a project")
def _run(world: dict[str, Any]) -> None:
    world.update(asyncio.run(_create(world["html"])))


@when("the browser transport enters a new project")
def _run_browser_transport(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_ui_navigation, "_NEW_PROJECT_PROBE_TIMEOUT_MS", 100)
    world.update(asyncio.run(_enter_browser_transport(world["html"])))


@then("the project is created and exactly one create request was sent")
def _created(world: dict[str, Any]) -> None:
    assert world["error"] is None, world["error"]
    assert world["project_id"] == PID
    assert len(world["create_requests"]) == 1


@then("the notice was handled before that request, without touching Sign out or the opt-ins")
def _order(world: dict[str, Any]) -> None:
    assert world["events"] == ["notice:next", "notice:continue", "create"], world["events"]


@then(
    "the notice was handled before the New project click, without touching Sign out or the opt-ins"
)
def _browser_order(world: dict[str, Any]) -> None:
    assert world["error"] is None, world["error"]
    assert world["events"] == ["notice:next", "notice:continue", "create"], world["events"]
    assert world["notice"] == 0
    assert world["signedOut"] is False
    assert world["optInChanges"] == 0


@then(
    "the notice was handled before selecting the projects tab and creating, "
    "without touching Sign out or the opt-ins"
)
def _order_redesigned(world: dict[str, Any]) -> None:
    assert world["events"] == ["notice:next", "notice:continue", "tab:projects", "create"], world[
        "events"
    ]
    assert world["signedOut"] is False
    assert world["optInChanges"] == 0
    assert world["notice"] == 0


@then("no create request is sent and the failure names the covered button")
def _no_create(world: dict[str, Any]) -> None:
    assert world["create_requests"] == []
    error = world["error"]
    assert error is not None
    assert "new-project button" in str(error) and "covered by" in str(error), str(error)
