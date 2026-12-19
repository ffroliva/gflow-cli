"""E2E for #2109: Flow's 2026-12-15 agent-centric composer unlocks direct generation via `/`.

Binds ``tests/features/agent_centric_direct_command.feature`` (``@e2e @e2e_auth``) — see
``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Cost: zero.** Every ``https://flow.google.com/**`` request is served locally by Playwright
route interception reproducing the measured 2026-12-15 DOM structure:
``flow-prompt-box.is-agent-centric``, ``button.settings-trigger-button[hidden]``,
``flow-agent-centric-nav-rail`` with ``add`` buttons, ``flow-direct-command-menu`` triggered
by typing ``/``, ``flow-direct-command-chip``, ``flow-prompt-box-settings``, and
``flow-add-menu-popover-content button.sidebar-upload-btn``.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Route, async_playwright
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.image import Aspect as ImageAspect
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.transports._mc_direct_command import (
    active_direct_command,
    dismiss_upload_popover,
    open_upload_chooser,
)
from gflow_cli.api.transports.migrated_composer import MigratedComposer, run_video
from gflow_cli.api.video import Aspect as VideoAspect
from gflow_cli.api.video import GenerateVideoRequest, Mode, VideoModel
from gflow_cli.config import reset_settings
from gflow_cli.errors import CreditCapExceededError, exit_code_for

scenarios("../features/agent_centric_direct_command.feature")

PROJECT_ID = "00000000-0000-0000-0000-000000002109"
PROJECT_URL = f"https://flow.google.com/project/{PROJECT_ID}"

_AGENT_CENTRIC_HTML = """<!doctype html><html><body>
<flow-agent-centric-nav-rail>
  <button class="action-button" onclick="window.__navRailClicked = true">
    <mat-icon>add</mat-icon>
  </button>
</flow-agent-centric-nav-rail>

<flow-prompt-box class="prompt-box-container compact is-agent-centric">
  <flow-creative-agent-prompt-box>
    <div id="frame-chips"></div>
    <div id="composer" class="ProseMirror" contenteditable="true"
         style="min-height:24px;border:1px solid #999"></div>
    <div class="bottom-controls">
      <button id="prompt-add" type="button" onclick="openAddPopover()">
        <mat-icon>add</mat-icon>
      </button>
      <div id="chip-slot"></div>
      <button id="settings-trigger" class="settings-trigger-button" hidden=""
              type="button" onclick="openSettingsPane()">Settings</button>
      <button class="agent-settings-button" type="button">
        <mat-icon>settings_2</mat-icon>
      </button>
    </div>
  </flow-creative-agent-prompt-box>
</flow-prompt-box>

<div id="overlay-root" class="cdk-overlay-container"></div>

<script>
window.__navRailClicked = false;
window.__activeCommand = null;
const overlayRoot = document.getElementById('overlay-root');
const composer = document.getElementById('composer');
const chipSlot = document.getElementById('chip-slot');
const frameChips = document.getElementById('frame-chips');
const trigger = document.getElementById('settings-trigger');
const promptAdd = document.getElementById('prompt-add');

function clearOverlays() { overlayRoot.innerHTML = ''; }

document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape') clearOverlays();
});

composer.addEventListener('input', () => {
  if (composer.textContent.includes('/')) {
    clearOverlays();
    overlayRoot.innerHTML = `
      <div class="cdk-overlay-pane">
        <flow-direct-command-menu>
          <div class="direct-command-options" role="listbox">
            <button class="direct-command-option" role="option" onclick="selectCmd('image')">
              <mat-icon>image</mat-icon>
            </button>
            <button class="direct-command-option" role="option" onclick="selectCmd('videocam')">
              <mat-icon>videocam</mat-icon>
            </button>
            <button class="direct-command-option" role="option" onclick="selectCmd('motion_blur')">
              <mat-icon>motion_blur</mat-icon>
            </button>
          </div>
        </flow-direct-command-menu>
      </div>`;
  }
});

window.selectCmd = (cmd) => {
  window.__activeCommand = cmd;
  composer.textContent = '';
  clearOverlays();
  chipSlot.innerHTML = `
    <flow-direct-command-chip>
      <mat-icon>${cmd}</mat-icon>
      <button class="direct-command-chip-remove" type="button" onclick="removeCmd()">
        <mat-icon>close</mat-icon>
      </button>
    </flow-direct-command-chip>`;
  trigger.removeAttribute('hidden');
  if (cmd === 'motion_blur') {
    promptAdd.style.display = 'none';
    frameChips.innerHTML =
      '<button class="empty-chip" type="button" onclick="openAddPopover()">Start</button>';
  } else {
    promptAdd.style.display = '';
    frameChips.innerHTML = '';
  }
};

window.removeCmd = () => {
  window.__activeCommand = null;
  chipSlot.innerHTML = '';
  frameChips.innerHTML = '';
  promptAdd.style.display = '';
  trigger.setAttribute('hidden', '');
};

function toggleRadio(btn) {
  const group = btn.closest('[role="radiogroup"]');
  group.querySelectorAll('[role="radio"]').forEach(r => r.setAttribute('aria-checked', 'false'));
  btn.setAttribute('aria-checked', 'true');
}

window.openSettingsPane = () => {
  clearOverlays();
  const isImg = window.__activeCommand === 'image';
  const modelLabel = isImg ? 'Nano Banana 2.1' : 'Omni 1.2 Flash';
  overlayRoot.innerHTML = `
    <div class="cdk-overlay-pane">
      <flow-prompt-box-settings>
        <flow-credit-cost-label class="settings-credit-cost">24 credits</flow-credit-cost-label>
        <div role="radiogroup">
          <button role="radio" aria-checked="true" onclick="toggleRadio(this)">
            <mat-icon>crop_16_9</mat-icon>16:9
          </button>
          <button role="radio" aria-checked="false" onclick="toggleRadio(this)">
            <mat-icon>crop_9_16</mat-icon>9:16
          </button>
        </div>
        <button type="button">${modelLabel}<mat-icon>arrow_drop_down</mat-icon></button>
        <div role="radiogroup">
          <button role="radio" aria-checked="true" onclick="toggleRadio(this)">x1</button>
          <button role="radio" aria-checked="false" onclick="toggleRadio(this)">x2</button>
        </div>
      </flow-prompt-box-settings>
    </div>`;
};

window.openAddPopover = () => {
  clearOverlays();
  overlayRoot.innerHTML = `
    <div class="cdk-overlay-pane">
      <flow-add-menu-popover-content>
        <input id="hidden-file" type="file" style="display:none" />
        <button class="sidebar-upload-btn" type="button"
                onclick="document.getElementById('hidden-file').click()">
          <mat-icon>upload</mat-icon>
        </button>
      </flow-add-menu-popover-content>
    </div>`;
};
</script>
</body></html>"""


@pytest.fixture(autouse=True)
def _agent_centric_composer_opted_in(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Allow uncapped scenarios to exercise the command picker."""
    monkeypatch.setenv("GFLOW_CLI_AGENT_CENTRIC_COMPOSER", "1")
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def world() -> dict[str, Any]:
    return {}


async def _run_commands_flow() -> dict[str, Any]:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await (await browser.new_context()).new_page()

            async def _handler(route: Route) -> None:
                await route.fulfill(status=200, content_type="text/html", body=_AGENT_CENTRIC_HTML)

            await page.route("https://flow.google.com/**", _handler)
            composer = MigratedComposer()
            surface = await composer.ensure_editor(page, PROJECT_ID, timeout_s=5.0)
            after_enter = await active_direct_command(page)

            await composer.apply_image_settings(
                page,
                GenerateImageRequest(
                    prompt="p", model=ImageModel.NARWHAL, aspect=ImageAspect.PORTRAIT, count=1
                ),
            )
            after_image = await active_direct_command(page)
            image_trigger_visible = await page.locator(
                ".settings-trigger-button"
            ).first.is_visible()

            await composer.apply_video_settings(
                page,
                GenerateVideoRequest(prompt="p", mode=Mode.T2V, aspect=VideoAspect.PORTRAIT),
            )
            after_video = await active_direct_command(page)

            await composer.apply_video_settings(
                page,
                GenerateVideoRequest(
                    prompt="p",
                    mode=Mode.I2V,
                    model=VideoModel.OMNI_1_2_FLASH,
                    aspect=VideoAspect.PORTRAIT,
                    start_image_ref_id="00000000-0000-0000-0000-000000000002",
                ),
            )
            after_animate = await active_direct_command(page)
            animate_trigger_visible = await page.locator(
                ".settings-trigger-button"
            ).first.is_visible()
            return {
                "surface": surface,
                "after_enter": after_enter,
                "after_image": after_image,
                "after_video": after_video,
                "after_animate": after_animate,
                "image_trigger_visible": image_trigger_visible,
                "animate_trigger_visible": animate_trigger_visible,
            }
        finally:
            await browser.close()


async def _run_upload_flow() -> dict[str, Any]:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await (await browser.new_context()).new_page()

            async def _handler(route: Route) -> None:
                await route.fulfill(status=200, content_type="text/html", body=_AGENT_CENTRIC_HTML)

            await page.route("https://flow.google.com/**", _handler)
            await page.goto(PROJECT_URL, wait_until="domcontentloaded")
            chooser, opened_popover = await open_upload_chooser(page)
            await dismiss_upload_popover(page)
            nav_clicked = await page.evaluate("() => Boolean(window.__navRailClicked)")
            popover_left = await page.locator(
                ".cdk-overlay-pane flow-add-menu-popover-content"
            ).count()
            return {
                "chooser": chooser is not None,
                "opened_popover": opened_popover,
                "nav_clicked": nav_clicked,
                "popover_left": popover_left,
            }
        finally:
            await browser.close()


#: Flow detaches the prompt box's add button after an attachment and mounts it again a moment
#: later (#2109); gflow's next upload starts inside that gap.
_REMOUNT_PROMPT_ADD = """() => {
  const btn = document.getElementById('prompt-add');
  const parent = btn.parentNode;
  const next = btn.nextSibling;
  btn.remove();
  setTimeout(() => parent.insertBefore(btn, next), 300);
}"""


async def _run_remount_uploads_flow() -> dict[str, Any]:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await (await browser.new_context()).new_page()

            async def _handler(route: Route) -> None:
                await route.fulfill(status=200, content_type="text/html", body=_AGENT_CENTRIC_HTML)

            await page.route("https://flow.google.com/**", _handler)
            await page.goto(PROJECT_URL, wait_until="domcontentloaded")
            opened: list[bool] = []
            for _ in range(3):
                chooser, opened_popover = await open_upload_chooser(page)
                opened.append(chooser is not None and opened_popover)
                await dismiss_upload_popover(page)
                await page.evaluate(_REMOUNT_PROMPT_ADD)
            return {"uploads_opened": opened}
        finally:
            await browser.close()


@given("a real browser serving the agent-centric project page locally, spending nothing")
def _given_browser(world: dict[str, Any]) -> None:
    world["ready"] = True


@when(
    "gflow enters the agent-centric project and switches between image, video, and animate commands"
)
def _when_commands(world: dict[str, Any]) -> None:
    world.update(asyncio.run(_run_commands_flow()))


@then("the settings trigger becomes visible for each command chip")
def _then_trigger_visible(world: dict[str, Any]) -> None:
    assert world["surface"] == "classic"
    assert world["after_enter"] == "videocam"
    assert world["after_image"] == "image"
    assert world["after_video"] == "videocam"
    assert world["after_animate"] == "motion_blur"
    assert world["image_trigger_visible"] is True
    assert world["animate_trigger_visible"] is True


@then("the legacy mode radio is skipped while settings apply cleanly")
def _then_settings_clean(world: dict[str, Any]) -> None:
    assert world["after_animate"] == "motion_blur"


async def _run_capped_flow() -> dict[str, Any]:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()

            async def serve_fixture(route: Route) -> None:
                await route.fulfill(content_type="text/html", body=_AGENT_CENTRIC_HTML)

            await page.route("**/*", serve_fixture)
            with pytest.raises(CreditCapExceededError) as caught:
                await run_video(
                    page,
                    GenerateVideoRequest(prompt="do not type", max_credits=1),
                    project_id=PROJECT_ID,
                    save=AsyncMock(),
                    poll_timeout_s=1,
                    download=False,
                    on_started=None,
                )
            return {
                "error": caught.value,
                "command": await active_direct_command(page),
                "draft": await page.locator("#composer").inner_text(),
            }
        finally:
            await browser.close()


@when("gflow requests one video with a 1-credit cap and the composer opt-in unset")
def _when_capped(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GFLOW_CLI_AGENT_CENTRIC_COMPOSER")
    reset_settings()
    world.update(asyncio.run(_run_capped_flow()))


@then("the 24-credit quote stops the request before prompt entry")
def _then_capped(world: dict[str, Any]) -> None:
    error = world["error"]
    assert exit_code_for(error) == 45
    assert error.quoted == 24 and error.max_credits == 1
    assert error.charged == "no"
    assert world["command"] == "videocam"
    assert not world["draft"].strip()


@when("gflow opens the upload chooser on the agent-centric project")
def _when_upload(world: dict[str, Any]) -> None:
    world.update(asyncio.run(_run_upload_flow()))


@then("the file chooser opens from the add-menu popover without clicking the nav rail")
def _then_upload_clean(world: dict[str, Any]) -> None:
    assert world["chooser"] is True
    assert world["opened_popover"] is True
    assert world["nav_clicked"] is False
    assert world["popover_left"] == 0


@when(
    "gflow uploads three local references while the prompt box remounts its add button "
    "after each one"
)
def _when_remount_uploads(world: dict[str, Any]) -> None:
    world.update(asyncio.run(_run_remount_uploads_flow()))


@then("every upload opens the file chooser from the add-menu popover")
def _then_every_upload_opened(world: dict[str, Any]) -> None:
    assert world["uploads_opened"] == [True, True, True]
