"""E2E for the image settings pane's ``1k``/``2k`` resolution radio (#1985).

Binds ``tests/features/image_resolution_e2e.feature``; its ``@e2e`` tags become pytest
markers, see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why a real browser.** The anchor is a CSS/DOM question: which of three structurally similar
radio groups (resolution, thinking level, count) the selector resolves to, and whether the
click is read back from ``aria-checked``. A fake locator returns whatever the test put in it.

**Cost: zero.** The pane is a local page whose structure is the one the 2026-12-12 spike
inventoried on Nano Banana 3 (``flow-toggles`` > ``mat-button-toggle-group[role=radiogroup]``
> ``button[role=radio]`` > ``span.toggle-text``): no Google, no profile, no credits. It does
not prove what Flow's server accepts, only what gflow clicks.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from playwright.async_api import async_playwright
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.api.image import ImageResolution
from gflow_cli.api.transports._mc_settings_pane import SETTINGS_PANE
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.errors import EXIT_CODE_MAP, ConfigurationError

scenarios("../features/image_resolution_e2e.feature")


def _group(texts: list[str], checked: int) -> str:
    buttons = "".join(
        f"<mat-button-toggle role='presentation'><button type='button' role='radio' "
        f"aria-checked='{'true' if i == checked else 'false'}'>"
        f"<span class='mat-button-toggle-label-content'><span class='toggle-label'>"
        f"<span class='toggle-text'>{text}</span></span></span></button></mat-button-toggle>"
        for i, text in enumerate(texts)
    )
    return (
        "<flow-toggles><mat-button-toggle-group role='radiogroup'>"
        f"{buttons}</mat-button-toggle-group></flow-toggles>"
    )


def _mode_group() -> str:
    return (
        "<flow-toggles><mat-button-toggle-group role='radiogroup'>"
        "<button role='radio' aria-checked='true'><mat-icon class='google-symbols'>image"
        "</mat-icon><span class='toggle-text'>Resim</span></button>"
        "<button role='radio' aria-checked='false'><mat-icon class='google-symbols'>videocam"
        "</mat-icon><span class='toggle-text'>Video</span></button>"
        "</mat-button-toggle-group></flow-toggles>"
    )


_SCRIPT = """
window.__clicks = 0;
document.querySelectorAll('mat-button-toggle-group').forEach(g => {
  const radios = [...g.querySelectorAll('[role=radio]')];
  radios.forEach(r => r.addEventListener('click', () => {
    window.__clicks += 1;
    radios.forEach(o => o.setAttribute('aria-checked', String(o === r)));
  }));
});
"""


def _pane(resolution: str | None, checked: str | None = None) -> str:
    """Pane in the spike's order: mode, model picker, [resolution], thinking, count."""
    groups = [_mode_group(), "<button class='model-select-trigger-content'>Nano</button>"]
    if resolution is not None and checked is not None:
        groups.append(_group(["1k", "2k"], ["1k", "2k"].index(checked)))
    groups.append(_group(["Düşük", "Orta", "Yüksek"], 1))
    groups.append(_group(["x1", "x2", "x3", "x4"], 0))
    return (
        "<!doctype html><html><body><div class='cdk-overlay-pane'><flow-prompt-box-settings>"
        + "".join(groups)
        + f"</flow-prompt-box-settings></div><script>{_SCRIPT}</script></body></html>"
    )


async def _drive(world: dict[str, Any]) -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(world["html"])
            pane = page.locator(SETTINGS_PANE)
            resolution = ImageResolution.from_cli(world["token"])
            assert resolution is not None
            try:
                await MigratedComposer()._select_image_resolution(page, pane, resolution)  # noqa: SLF001
                world["error"] = None
            except BaseException as exc:  # noqa: BLE001 - the failure IS the assertion
                world["error"] = exc
            finally:
                groups = pane.locator("[role='radiogroup']")
                world["checked"] = [
                    [
                        (await radio.text_content() or "").strip()
                        for radio in await group.locator(
                            "[role='radio'][aria-checked='true']"
                        ).all()
                    ]
                    for group in [groups.nth(i) for i in range(await groups.count())]
                ]
                world["clicks"] = await page.evaluate("() => window.__clicks")
        finally:
            await browser.close()


@pytest.fixture
def world() -> dict[str, Any]:
    return {}


@given(parsers.parse('the Nano Banana 3 image settings pane with "{checked}" checked'))
def _nb3_pane(world: dict[str, Any], checked: str) -> None:
    world["html"] = _pane("pane", checked)


@given("the Nano 2 image settings pane with no resolution group")
def _nano2_pane(world: dict[str, Any]) -> None:
    world["html"] = _pane(None)


@when(parsers.parse('the driver binds the image resolution "{token}"'))
def _bind(world: dict[str, Any], token: str) -> None:
    world["token"] = token
    asyncio.run(_drive(world))


@then(parsers.parse('the "{token}" radio is checked'))
def _checked(world: dict[str, Any], token: str) -> None:
    assert world["checked"][1] == [token], world["checked"]


@then("the thinking-level and count groups are unchanged")
def _others_unchanged(world: dict[str, Any]) -> None:
    assert world["checked"][2] == ["Orta"], world["checked"]
    assert world["checked"][3] == ["x1"], world["checked"]
    assert world["clicks"] == 1, world["clicks"]


@then("nothing is raised")
def _no_error(world: dict[str, Any]) -> None:
    assert world["error"] is None, f"binding the resolution raised {world['error']!r}"


@then("it fails with exit 11 naming that no resolution control is rendered")
def _refused(world: dict[str, Any]) -> None:
    error = world["error"]
    assert isinstance(error, ConfigurationError), f"expected exit 11, got {error!r}"
    assert EXIT_CODE_MAP[type(error)] == 11
    assert error.charged == "no"
    assert "no image resolution control" in error.detail, error.detail


@then("no radio was clicked")
def _no_click(world: dict[str, Any]) -> None:
    assert world["clicks"] == 0, world["clicks"]
