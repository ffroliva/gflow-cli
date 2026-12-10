"""Real-Chromium BDD e2e for #1939: prompt typing recovery with chips, multiline DOM, and dialogs.

Binds ``tests/features/changelog_dialog_prompt_typing.feature`` (``@e2e @e2e_auth``).
Runs entirely offline against local route-intercepted HTML in headless Chromium ($0 cost).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from playwright.async_api import Route, async_playwright
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.transports import migrated_video_edit
from gflow_cli.api.transports._mc_common import _CARET_TO_END_JS, COMPOSER
from gflow_cli.api.transports._mc_page_guards import PROMPT_TEXT_JS, insert_prompt_text
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.transports.migrated_extend import EXTEND_MENTION_CHIP, EXTEND_PROMPT

scenarios("../features/changelog_dialog_prompt_typing.feature")

_PAGE_URL = "https://flow.google.com/project/e2e-changelog-prompt-typing"

#: Opens `#changelog-dialog` once on the target editor's first `beforeinput`, moves focus
#: to `button[cdkfocusinitial]`, and blocks that first uncommitted input so the real browser
#: triggers recovery deterministically without wall-clock races.
_CHANGELOG_SCRIPT = """
window.__installSteal = (selector) => {
  const target = document.querySelector(selector);
  target.addEventListener('beforeinput', (e) => {
    if (window.__stoleOnce) return;
    window.__stoleOnce = true;
    e.preventDefault();
    const el = (tag, attrs, parent, text) => {
      const node = document.createElement(tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      if (text) node.textContent = text;
      parent.appendChild(node);
      return node;
    };
    const c = el('div', {class: 'cdk-overlay-container',
                         style: 'position:fixed;inset:0;z-index:100000'}, document.body);
    el('div', {class: 'cdk-overlay-backdrop cdk-overlay-backdrop-showing',
               style: 'position:fixed;inset:0;background:rgba(0,0,0,.5)'}, c);
    const pane = el('div', {class: 'cdk-overlay-pane mat-mdc-dialog-panel',
                            style: 'position:fixed;top:72px;left:320px;width:640px'}, c);
    const d = el('mat-dialog-container', {id: 'changelog-dialog', role: 'dialog',
                                          'aria-modal': 'false', style: 'display:block'}, pane);
    el('button', {'flow-button': ''}, d, 'View all changelogs')
      .addEventListener('click', () => { window.__viewAll = true; });
    const ok = el('button', {'flow-button': '', cdkfocusinitial: ''}, d, 'Get started');
    ok.addEventListener('click', () => { window.__started = true; c.remove(); });
    ok.focus();
  });
};
"""

_REPLACE_HTML = (
    "<!doctype html><html><body>"
    "<flow-prompt-box><div class='ProseMirror' contenteditable='true'></div></flow-prompt-box>"
    f"<script>{_CHANGELOG_SCRIPT} window.__installSteal(\"[contenteditable='true']\");</script>"
    "</body></html>"
)

_EXTEND_HTML = (
    "<!doctype html><html><body>"
    "<flow-edit-video-prompt-box><div class='ProseMirror' contenteditable='true'>"
    "<span class='mention-chip' contenteditable='false'>@Alice</span>"
    "</div></flow-edit-video-prompt-box>"
    f"<script>{_CHANGELOG_SCRIPT}"
    " window.__installSteal('flow-edit-video-prompt-box .ProseMirror');</script>"
    "</body></html>"
)

_LOCAL_EDIT_HTML = (
    "<!doctype html><html><body>"
    "<div id='decoy' contenteditable='true'>decoy</div>"
    "<flow-prompt-box><div class='ProseMirror' contenteditable='true'>"
    "<button class='chip-container' contenteditable='false'>"
    "<mat-icon>videocam</mat-icon>clip</button>"
    "</div></flow-prompt-box>"
    f"<script>{_CHANGELOG_SCRIPT}"
    " window.__installSteal(\"flow-prompt-box [contenteditable='true']\");</script>"
    "</body></html>"
)


async def _run_in_page(html: str, fn: Any) -> dict[str, Any]:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await (await browser.new_context()).new_page()

            async def _route(route: Route) -> None:
                await route.fulfill(status=200, content_type="text/html", body=html)

            await page.route("https://flow.google.com/**", _route)
            await page.goto(_PAGE_URL, wait_until="domcontentloaded")
            return await fn(page)
        finally:
            await browser.close()


@pytest.fixture
def world() -> dict[str, Any]:
    return {}


@given("a real Chromium composer page where the changelog dialog steals focus on typing")
def _given_replace(world: dict[str, Any]) -> None:
    async def _run(page: Any) -> dict[str, Any]:
        await MigratedComposer().send_prompt(page, "line one\n\nline two", append=False)
        dom = await page.evaluate(PROMPT_TEXT_JS, [COMPOSER, ""])
        flags = await page.evaluate(
            "() => ({started: !!window.__started, viewAll: !!window.__viewAll})"
        )
        return {"dom": dom, **flags}

    world["exec"] = lambda: _run_in_page(_REPLACE_HTML, _run)


@when("MigratedComposer sends a multiline replace prompt")
def _when_replace(world: dict[str, Any]) -> None:
    world.update(asyncio.run(world["exec"]()))


@then("the changelog was dismissed through its initial-focus button only")
def _then_dismissed(world: dict[str, Any]) -> None:
    assert world["started"] is True
    assert world["viewAll"] is False


@then("the main composer holds both lines of the prompt")
def _then_replace(world: dict[str, Any]) -> None:
    assert world["dom"]["found"] is True
    assert " ".join(world["dom"]["text"].split()) == "line one line two"


@given(
    "a real Chromium extend page holding a mention chip touching the caret "
    "where the changelog steals focus"
)
def _given_extend(world: dict[str, Any]) -> None:
    async def _run(page: Any) -> dict[str, Any]:
        await page.locator(EXTEND_PROMPT).first.click()
        await page.evaluate(_CARET_TO_END_JS, EXTEND_PROMPT)
        await insert_prompt_text(
            page,
            "pan left\nfade out",
            selector=EXTEND_PROMPT,
            append=True,
            chip_selectors=EXTEND_MENTION_CHIP,
            caret_to_end_js=_CARET_TO_END_JS,
        )
        dom = await page.evaluate(PROMPT_TEXT_JS, [EXTEND_PROMPT, EXTEND_MENTION_CHIP])
        chip_count = await page.locator(EXTEND_MENTION_CHIP).count()
        chip_text = await page.locator(EXTEND_MENTION_CHIP).first.text_content()
        return {"dom": dom, "chip_count": chip_count, "chip_text": chip_text}

    world["exec"] = lambda: _run_in_page(_EXTEND_HTML, _run)


@when("insert_prompt_text appends a multiline prompt into the extend box")
def _when_extend(world: dict[str, Any]) -> None:
    world.update(asyncio.run(world["exec"]()))


@then("the extend mention chip stays attached untouched")
def _then_extend_chip(world: dict[str, Any]) -> None:
    assert world["chip_count"] == 1
    assert world["chip_text"] == "@Alice"


@then("the extend box holds the multiline prompt without chip leakage")
def _then_extend_text(world: dict[str, Any]) -> None:
    assert world["dom"]["found"] is True
    assert " ".join(world["dom"]["text"].split()) == "pan left fade out"


@given(
    "a real Chromium local-edit page with an earlier decoy editor and a chip "
    "where the changelog steals focus"
)
def _given_local_edit(world: dict[str, Any]) -> None:
    async def _run(page: Any) -> dict[str, Any]:
        sel = migrated_video_edit.MAIN_COMPOSER_SELECTOR
        await page.locator(sel).first.click()
        await page.evaluate(_CARET_TO_END_JS, sel)
        await MigratedComposer().send_prompt(page, "line one\nline two", append=True, selector=sel)
        await migrated_video_edit._require_prompt(page, sel, "line one\nline two")  # noqa: SLF001
        decoy = await page.locator("#decoy").text_content()
        return {"decoy": decoy, "require_passed": True}

    world["exec"] = lambda: _run_in_page(_LOCAL_EDIT_HTML, _run)


@when("MigratedComposer appends a multiline prompt scoped to MAIN_COMPOSER_SELECTOR")
def _when_local_edit(world: dict[str, Any]) -> None:
    world.update(asyncio.run(world["exec"]()))


@then("the decoy editor remains unchanged")
def _then_decoy(world: dict[str, Any]) -> None:
    assert world["decoy"] == "decoy"


@then("_require_prompt accepts the multiline prompt on MAIN_COMPOSER_SELECTOR")
def _then_require_ok(world: dict[str, Any]) -> None:
    assert world["require_passed"] is True
