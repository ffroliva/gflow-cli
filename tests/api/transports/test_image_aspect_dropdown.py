"""#1772: the image settings pane's two aspect shapes.

* radio variant (measured here): `[role='radio']` chips carrying a `crop_*` ligature;
* dropdown variant (reported on an `id`-locale account): `button.aspect-ratio-menu-trigger`
  with `arrow_drop_down`, rendered BEFORE the model picker, opening
  `[role='menuitemradio']` items labelled with the ratio token plus a translated word.

The model picker must never resolve to the aspect trigger, and the aspect must bind in both.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from gflow_cli.api.image import Aspect, Model
from gflow_cli.api.transports import _mc_common, _mc_settings_pane
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.errors import EXIT_CODE_MAP, ConfigurationError, UiSelectorDriftError

_RATIOS = ["8:1", "4:1", "21:9", "16:9", "3:2", "4:3", "5:4", "1:8", "1:4", "9:16"]
_RATIOS += ["2:3", "3:4", "4:5", "1:1"]


def _dropdown_pane(shown: str) -> tuple[Any, Any, Any]:
    """A pane in the dropdown variant, its aspect trigger, and the page holding the menu."""
    state = {"shown": shown}
    trigger = MagicMock()
    trigger.count = AsyncMock(return_value=1)
    trigger.text_content = AsyncMock(side_effect=lambda: f"{state['shown']} arrow_drop_down")
    trigger.click = AsyncMock()
    pane = MagicMock()
    pane.locator.side_effect = lambda sel: (
        MagicMock(first=trigger) if sel == _mc_common.IMAGE_ASPECT_MENU_TRIGGER else MagicMock()
    )
    labels = [f"{r} Rasio" for r in _RATIOS]  # the word is translated; the token is not
    items = MagicMock()
    items.first.wait_for = AsyncMock()
    items.all_text_contents = AsyncMock(return_value=labels)

    def _nth(i: int) -> Any:
        item = MagicMock()

        async def _click(**_: Any) -> None:
            state["shown"] = _RATIOS[i]

        item.click = AsyncMock(side_effect=_click)
        return item

    items.nth.side_effect = _nth
    page = MagicMock()
    page.locator.side_effect = lambda sel: (
        items if sel == _mc_settings_pane.MENU_ITEM_RADIO else None
    )
    page.keyboard.press = AsyncMock()
    return pane, trigger, page


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("aspect", "token"),
    [
        (Aspect.PORTRAIT, "9:16"),
        (Aspect.SQUARE, "1:1"),
        (Aspect.PORTRAIT_FOUR_FIVE, "4:5"),
        (Aspect.LANDSCAPE_TWENTY_ONE_NINE, "21:9"),
        (Aspect.LANDSCAPE_EIGHT_ONE, "8:1"),
        (Aspect.PORTRAIT_ONE_EIGHT, "1:8"),
        (Aspect.LANDSCAPE_THREE_TWO, "3:2"),
        (Aspect.PORTRAIT_TWO_THREE, "2:3"),
        (Aspect.LANDSCAPE_FIVE_FOUR, "5:4"),
        (Aspect.LANDSCAPE_FOUR_ONE, "4:1"),
        (Aspect.PORTRAIT_ONE_FOUR, "1:4"),
    ],
)
async def test_dropdown_variant_binds_the_ratio_token(aspect: Aspect, token: str) -> None:
    pane, trigger, page = _dropdown_pane("16:9")
    composer = MigratedComposer()
    composer._select = AsyncMock(side_effect=AssertionError("no radio in this variant"))  # type: ignore[method-assign]  # noqa: SLF001
    await composer._select_image_aspect(page, pane, aspect)  # noqa: SLF001
    trigger.click.assert_awaited_once()
    assert token in await trigger.text_content()


@pytest.mark.asyncio
async def test_dropdown_variant_already_showing_the_ratio_does_not_click() -> None:
    pane, trigger, page = _dropdown_pane("9:16")
    await MigratedComposer()._select_image_aspect(page, pane, Aspect.PORTRAIT)  # noqa: SLF001
    trigger.click.assert_not_awaited()


@pytest.mark.asyncio
async def test_dropdown_variant_without_the_ratio_is_drift_not_a_wrong_click() -> None:
    pane, _trigger, page = _dropdown_pane("16:9")
    items = page.locator(_mc_settings_pane.MENU_ITEM_RADIO)
    items.all_text_contents = AsyncMock(return_value=["21:9 Rasio", "1:16 Rasio"])
    with pytest.raises(UiSelectorDriftError, match="matched 0 entries"):
        await MigratedComposer()._select_image_aspect(page, pane, Aspect.SQUARE)  # noqa: SLF001
    items.nth.assert_not_called()


@pytest.mark.asyncio
async def test_an_aspect_option_click_that_expires_is_drift_not_a_raw_timeout() -> None:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    pane, _trigger, page = _dropdown_pane("16:9")
    items = page.locator(_mc_settings_pane.MENU_ITEM_RADIO)
    stuck = MagicMock()
    stuck.click = AsyncMock(side_effect=PlaywrightTimeoutError("Timeout 4000ms exceeded."))
    items.nth.side_effect = lambda _i: stuck
    composer = MigratedComposer()
    composer._why_the_click_missed = AsyncMock(return_value="aspect option: covered")  # type: ignore[method-assign]  # noqa: SLF001
    with pytest.raises(UiSelectorDriftError, match="aspect option: covered"):
        await composer._select_image_aspect(page, pane, Aspect.PORTRAIT)  # noqa: SLF001


@pytest.mark.asyncio
async def test_an_aspect_menu_that_never_opens_is_drift_not_a_raw_timeout() -> None:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    pane, _trigger, page = _dropdown_pane("16:9")
    items = page.locator(_mc_settings_pane.MENU_ITEM_RADIO)
    items.first.wait_for = AsyncMock(side_effect=PlaywrightTimeoutError("Timeout 5000ms exceeded."))
    with pytest.raises(UiSelectorDriftError, match="image aspect menu .* did not open"):
        await MigratedComposer()._select_image_aspect(page, pane, Aspect.PORTRAIT)  # noqa: SLF001
    items.nth.assert_not_called()


@pytest.mark.asyncio
async def test_a_browser_closed_while_the_aspect_menu_opens_is_not_drift() -> None:
    from playwright.async_api import Error as PlaywrightError

    closed = PlaywrightError("Target page, context or browser has been closed")
    pane, _trigger, page = _dropdown_pane("16:9")
    page.locator(_mc_settings_pane.MENU_ITEM_RADIO).first.wait_for = AsyncMock(side_effect=closed)
    with pytest.raises(PlaywrightError) as ei:
        await MigratedComposer()._select_image_aspect(page, pane, Aspect.PORTRAIT)  # noqa: SLF001
    assert ei.value is closed  # travels unchanged, so the session maps it to a closed browser


def test_the_aspect_menu_is_one_of_our_blocking_overlays() -> None:
    page = MagicMock()
    MigratedComposer()._blocking_overlays(page)  # noqa: SLF001
    contained = page.locator.call_args_list[-1].args[0]
    assert _mc_settings_pane.MENU_ITEM_RADIO in contained, contained


@pytest.mark.asyncio
async def test_dropdown_trigger_that_updates_late_is_read_back_not_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pane, trigger, page = _dropdown_pane("16:9")
    monkeypatch.setattr(_mc_settings_pane.asyncio, "sleep", AsyncMock())
    reads = iter(["16:9 arrow_drop_down", "16:9 arrow_drop_down", "16:9 arrow_drop_down"])
    trigger.text_content = AsyncMock(side_effect=lambda: next(reads, "9:16 arrow_drop_down"))
    await MigratedComposer()._select_image_aspect(page, pane, Aspect.PORTRAIT)  # noqa: SLF001


@pytest.mark.asyncio
async def test_dropdown_trigger_that_never_shows_the_choice_is_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pane, trigger, page = _dropdown_pane("16:9")
    monkeypatch.setattr(_mc_settings_pane.asyncio, "sleep", AsyncMock())
    trigger.text_content = AsyncMock(return_value="16:9 arrow_drop_down")
    with pytest.raises(UiSelectorDriftError, match="after choosing 9:16"):
        await MigratedComposer()._select_image_aspect(page, pane, Aspect.PORTRAIT)  # noqa: SLF001


@pytest.mark.asyncio
async def test_radio_variant_keeps_the_ligature_radio() -> None:
    pane = MagicMock()
    pane.locator.return_value.first.count = AsyncMock(return_value=0)
    composer = MigratedComposer()
    composer._select = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    await composer._select_image_aspect(MagicMock(), pane, Aspect.PORTRAIT)  # noqa: SLF001
    composer._select.assert_awaited_once()  # noqa: SLF001
    assert composer._select.await_args.kwargs == {"axis": "aspect", "lig": "crop_9_16"}  # noqa: SLF001


@pytest.mark.asyncio
@pytest.mark.parametrize("aspect", [Aspect.PORTRAIT_FOUR_FIVE, Aspect.LANDSCAPE_TWENTY_ONE_NINE])
async def test_radio_variant_refuses_dropdown_only_aspect_before_click(aspect: Aspect) -> None:
    pane = MagicMock()
    pane.locator.return_value.first.count = AsyncMock(return_value=0)
    composer = MigratedComposer()
    composer._select = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    with pytest.raises(ConfigurationError) as ei:
        await composer._select_image_aspect(MagicMock(), pane, aspect)  # noqa: SLF001
    assert EXIT_CODE_MAP[type(ei.value)] == 11
    assert ei.value.charged == "no"
    assert ei.value.retryable is False
    assert "16:9, 9:16, 1:1, 4:3, 3:4" in ei.value.detail
    composer._select.assert_not_awaited()  # noqa: SLF001


@pytest.mark.asyncio
async def test_the_model_picker_selector_excludes_the_aspect_trigger() -> None:
    pane = MagicMock()
    pane.locator.return_value.filter.return_value.first.wait_for = AsyncMock()
    await _mc_common._visible_model_picker(MagicMock(), pane, what="image model picker")  # noqa: SLF001
    assert pane.locator.call_args.args[0] == "button:not(.aspect-ratio-menu-trigger)"


@pytest.mark.parametrize(
    ("token", "text", "hit"),
    [("1:1", "1:1 Persegi", True), ("1:1", "21:1", False), ("1:1", "1:16", False)],
)
def test_aspect_token_is_matched_whole(token: str, text: str, hit: bool) -> None:
    assert bool(_mc_settings_pane.aspect_token_pattern(token).search(text)) is hit


@pytest.mark.asyncio
async def test_apply_image_settings_routes_aspect_through_the_variant_aware_path() -> None:
    from gflow_cli.api.image import GenerateImageRequest

    composer = MigratedComposer()
    composer._open_pane = AsyncMock(return_value=MagicMock())  # type: ignore[method-assign]  # noqa: SLF001
    composer._close_pane = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    composer._select = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    composer._select_image_model = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    composer._select_image_aspect = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    req = GenerateImageRequest(prompt="p", model=Model.NARWHAL, aspect=Aspect.PORTRAIT)
    await composer.apply_image_settings(MagicMock(), req)
    composer._select_image_aspect.assert_awaited_once()  # noqa: SLF001
    assert all(c.kwargs.get("axis") != "aspect" for c in composer._select.await_args_list)  # noqa: SLF001
