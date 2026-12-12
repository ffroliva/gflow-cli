"""E2E for the image settings pane's aspect dropdown (#1772, #1773).

Binds ``tests/features/image_aspect_dropdown_e2e.feature``; its ``@e2e`` tags become pytest
markers, see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why a real browser.** The defect is in what a CSS selector resolves to: the model picker
was ``button`` filtered by an ``arrow_drop_down`` icon, ``.first``, and the aspect dropdown
carries the same icon ahead of it. A fake locator returns whatever the test put in it, so
only a real DOM shows which button the selector clicks.

**Cost: zero.** The pane is a local page built from the DOM reported in #1772 (the
dropdown variant is served to some accounts only, so the pane is reproduced): no Google,
no profile, no credits.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from playwright.async_api import async_playwright
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.api.image import Aspect, Model
from gflow_cli.api.transports._mc_settings_pane import SETTINGS_PANE
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.errors import EXIT_CODE_MAP, ConfigurationError, UiSelectorDriftError

scenarios("../features/image_aspect_dropdown_e2e.feature")

ALL_RATIOS = ["8:1", "4:1", "21:9", "16:9", "3:2", "4:3", "5:4", "1:8", "1:4", "9:16"]
ALL_RATIOS += ["2:3", "3:4", "4:5", "1:1"]
MODELS = ["Nano Banana Pro", "Nano Banana 2 Lite", "Nano Banana 2.1"]
ASPECTS = {ratio: Aspect.from_cli(ratio) for ratio in ALL_RATIOS}
IMAGE_MODELS = {"Nano Banana Pro": Model.GEM_PIX_2}

#: Two `mat-mdc-menu-trigger` buttons with the same icon, the aspect dropdown first, as
#: #1772 read the pane. Each opens its own overlay menu; a click on an item updates the
#: trigger's label and closes the menu, so the clicked item detaches.
_SCRIPT = """
  const RATIOS = __RATIOS__, MODELS = __MODELS__;
  function openMenu(trigger, role, labels, suffix) {
    const pane = document.createElement('div');
    pane.className = 'cdk-overlay-pane';
    const menu = document.createElement('div');
    menu.setAttribute('role', 'menu');
    for (const label of labels) {
      const item = document.createElement('button');
      item.setAttribute('role', role);
      item.innerHTML = '<span>' + label + suffix + '</span>';
      item.addEventListener('click', () => {
        trigger.querySelector('.label').textContent = label;
        pane.remove();
      });
      menu.appendChild(item);
    }
    pane.appendChild(menu);
    document.body.appendChild(pane);
  }
  const aspect = document.querySelector('button.aspect-ratio-menu-trigger');
  aspect.addEventListener('click', () => openMenu(aspect, 'menuitemradio', RATIOS, ' Rasio'));
  const model = document.querySelector('button.model-trigger');
  model.addEventListener('click', () => openMenu(model, 'menuitem', MODELS, ''));
"""


def _page(shown: str, ratios: list[str]) -> str:
    script = _SCRIPT.replace("__RATIOS__", json.dumps(ratios))
    script = script.replace("__MODELS__", json.dumps(MODELS))
    return f"""<!doctype html><html><body>
      <div class="cdk-overlay-pane"><flow-prompt-box-settings>
        <button class="mat-mdc-menu-trigger aspect-ratio-menu-trigger" aria-haspopup="menu">
          <span class="label">{shown}</span><mat-icon>arrow_drop_down</mat-icon></button>
        <button class="mat-mdc-menu-trigger model-trigger" aria-haspopup="menu">
          <span class="label">Nano Banana 2.1</span><mat-icon>arrow_drop_down</mat-icon></button>
      </flow-prompt-box-settings></div>
      <script>{script}</script></body></html>"""


def _legacy_radio_page(selected_ligature: str) -> str:
    radios = [
        ("crop_16_9", "16:9"),
        ("crop_landscape", "4:3"),
        ("crop_square", "1:1"),
        ("crop_portrait", "3:4"),
        ("crop_9_16", "9:16"),
    ]
    buttons = "".join(
        f"<button role='radio' aria-checked='{'true' if lig == selected_ligature else 'false'}' "
        f"onclick='window.__clicks = (window.__clicks || 0) + 1'>"
        f"<mat-icon>{lig}</mat-icon><span>{label}</span></button>"
        for lig, label in radios
    )
    return (
        "<!doctype html><html><body>"
        "<div class='cdk-overlay-pane'><flow-prompt-box-settings>"
        f"<div role='radiogroup'>{buttons}</div>"
        "</flow-prompt-box-settings></div>"
        "<script>window.__clicks = 0;</script></body></html>"
    )


async def _drive(world: dict[str, Any]) -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(world["html"])
            pane = page.locator(SETTINGS_PANE)
            composer = MigratedComposer()
            try:
                if "model" in world:
                    model = IMAGE_MODELS[world["model"]]
                    await composer._select_image_model(page, pane, model)  # noqa: SLF001
                else:
                    aspect = ASPECTS[world["aspect"]]
                    await composer._select_image_aspect(page, pane, aspect)  # noqa: SLF001
                world["error"] = None
            except BaseException as exc:  # noqa: BLE001 - the failure IS the assertion
                world["error"] = exc
            finally:
                labels = pane.locator(".label")
                if await labels.count() >= 2:
                    world["aspect_shown"] = (await labels.nth(0).text_content() or "").strip()
                    world["model_shown"] = (await labels.nth(1).text_content() or "").strip()
                world["radio_clicks"] = await page.evaluate("() => window.__clicks || 0")
        finally:
            await browser.close()


@pytest.fixture
def world() -> dict[str, Any]:
    return {}


@given(parsers.parse('the image settings pane with the aspect dropdown first, showing "{shown}"'))
def _pane(world: dict[str, Any], shown: str) -> None:
    world["html"] = _page(shown, ALL_RATIOS)


@given(
    parsers.parse('the image settings pane with a dropdown that lists only "{a}" and "{b}"'),
)
def _short_pane(world: dict[str, Any], a: str, b: str) -> None:
    world["html"] = _page(a, [a, b])


@given(parsers.parse('the legacy 5-radio image settings pane with "{shown}" selected'))
def _legacy_pane(world: dict[str, Any], shown: str) -> None:
    ligatures = {
        "16:9": "crop_16_9",
        "4:3": "crop_landscape",
        "1:1": "crop_square",
        "3:4": "crop_portrait",
        "9:16": "crop_9_16",
    }
    world["html"] = _legacy_radio_page(ligatures[shown])


@when(parsers.parse('the driver binds the image model "{name}"'))
def _bind_model(world: dict[str, Any], name: str) -> None:
    world["model"] = name
    asyncio.run(_drive(world))


@when(parsers.parse('the driver binds the aspect "{token}"'))
def _bind_aspect(world: dict[str, Any], token: str) -> None:
    world["aspect"] = token
    asyncio.run(_drive(world))


@then(parsers.parse('the model picker shows "{name}"'))
def _model_shown(world: dict[str, Any], name: str) -> None:
    assert world["error"] is None, f"binding the model raised {world['error']!r}"
    assert world["model_shown"] == name, world["model_shown"]


@then(parsers.parse('the aspect dropdown still shows "{token}"'))
@then(parsers.parse('the aspect dropdown shows "{token}"'))
def _aspect_shown(world: dict[str, Any], token: str) -> None:
    assert world["aspect_shown"] == token, world["aspect_shown"]


@then("nothing is raised")
def _no_error(world: dict[str, Any]) -> None:
    assert world["error"] is None, f"binding the aspect raised {world['error']!r}"


@then("it fails with exit 23 naming the offered entries")
def _refused(world: dict[str, Any]) -> None:
    error = world["error"]
    assert isinstance(error, UiSelectorDriftError), f"expected exit 23, got {error!r}"
    assert EXIT_CODE_MAP[type(error)] == 23
    assert "16:9 Rasio" in error.detail and "21:9 Rasio" in error.detail, error.detail


@then("it fails with exit 11 naming the requested ratio and the five legacy ratios")
def _refused_legacy(world: dict[str, Any]) -> None:
    error = world["error"]
    assert isinstance(error, ConfigurationError), f"expected exit 11, got {error!r}"
    assert EXIT_CODE_MAP[type(error)] == 11
    assert error.charged == "no"
    assert error.retryable is False
    assert world["aspect"] in error.detail
    assert "16:9, 9:16, 1:1, 4:3, 3:4" in error.detail, error.detail


@then("no legacy radio was clicked")
def _no_legacy_click(world: dict[str, Any]) -> None:
    assert world["radio_clicks"] == 0, world["radio_clicks"]
