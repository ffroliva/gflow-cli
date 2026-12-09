"""#1773: a model picker whose menu does not open (or whose click expires) must raise
UiSelectorDriftError (exit 23, nothing submitted), never a raw Playwright TimeoutError
(exit 1, ``charged: maybe``). The video twin already did; the image path did not."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.video import VideoModel
from gflow_cli.errors import UiSelectorDriftError


def _pane_with_picker(text: str) -> tuple[Any, Any]:
    button = MagicMock()
    button.wait_for = AsyncMock()
    button.text_content = AsyncMock(return_value=text)
    button.click = AsyncMock()
    pane = MagicMock()
    pane.locator.return_value.filter.return_value.first = button
    return pane, button


def _page_whose_menu_never_opens() -> Any:
    page = MagicMock()
    page.locator.return_value.first.wait_for = AsyncMock(
        side_effect=PlaywrightTimeoutError("Timeout 5000ms exceeded.")
    )
    return page


@pytest.mark.asyncio
async def test_an_image_model_menu_that_never_opens_is_drift_not_a_raw_timeout() -> None:
    pane, button = _pane_with_picker("arrow_drop_downNano Banana Pro")
    with pytest.raises(UiSelectorDriftError, match="image model menu") as ei:
        await MigratedComposer()._select_image_model(  # noqa: SLF001
            _page_whose_menu_never_opens(), pane, ImageModel.NARWHAL
        )
    button.click.assert_awaited_once()
    assert "Nano Banana Pro" in ei.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("select", "model"),
    [("_select_image_model", ImageModel.NARWHAL), ("_select_model", VideoModel.VEO_3_1_FAST)],
)
async def test_a_model_picker_click_that_expires_is_drift(select: str, model: Any) -> None:
    pane, button = _pane_with_picker("arrow_drop_downSomething else")
    button.click = AsyncMock(side_effect=PlaywrightTimeoutError("Timeout 4000ms exceeded."))
    button.evaluate = AsyncMock(return_value={"visible": True, "enabled": True})
    with pytest.raises(UiSelectorDriftError, match="model picker"):
        await getattr(MigratedComposer(), select)(MagicMock(), pane, model)


@pytest.mark.asyncio
async def test_a_browser_closed_while_the_image_model_menu_opens_is_not_drift() -> None:
    from playwright.async_api import Error as PlaywrightError

    closed = PlaywrightError("Target page, context or browser has been closed")
    page = MagicMock()
    page.locator.return_value.first.wait_for = AsyncMock(side_effect=closed)
    pane, _button = _pane_with_picker("arrow_drop_downNano Banana Pro")
    with pytest.raises(PlaywrightError) as ei:
        await MigratedComposer()._select_image_model(page, pane, ImageModel.NARWHAL)  # noqa: SLF001
    assert ei.value is closed  # travels unchanged, so the session maps it to a closed browser
