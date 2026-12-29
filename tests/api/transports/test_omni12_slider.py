"""The model-specific slider must bind exact seconds or refuse before Send."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.errors import UiSelectorDriftError


class Slider:
    def __init__(self, maximum: str = "12", enabled: bool = True, stuck: bool = False):
        self.maximum, self.enabled, self.stuck = maximum, enabled, stuck
        self.value = 5
        self.presses: list[str] = []
        self.first = self

    async def count(self):
        return 1

    async def wait_for(self, **kwargs):
        pass

    async def get_attribute(self, name):
        return {"min": "0", "max": self.maximum, "step": "1"}[name]

    async def is_enabled(self):
        return self.enabled

    async def input_value(self):
        return str(self.value)

    async def inner_text(self):
        return f"{self.value + 3} 秒"

    async def evaluate(self, _expr):
        return "ltr"

    async def press(self, key):
        self.presses.append(key)
        if not self.stuck:
            self.value = 0 if key == "Home" else self.value + 1


async def select(slider, seconds):
    component = SimpleNamespace(locator=lambda _: slider)
    pane = SimpleNamespace(locator=lambda _: component)
    menu = SimpleNamespace(first=SimpleNamespace(wait_for=AsyncMock()))
    page = SimpleNamespace(locator=lambda _: menu)
    await MigratedComposer()._select_omni12_duration(page, pane, seconds)


@pytest.mark.parametrize("seconds", range(3, 16))
async def test_exact_seconds(seconds: int):
    slider = Slider()
    await select(slider, seconds)
    assert slider.value == seconds - 3


async def test_free_account_binds_its_longest_offered_duration():
    slider = Slider("7")
    await select(slider, 10)
    assert slider.value == 7


async def test_model_menu_that_never_closes_is_drift_not_a_raw_timeout():
    slider = Slider()
    component = SimpleNamespace(locator=lambda _: slider)
    pane = SimpleNamespace(locator=lambda _: component)
    stuck = SimpleNamespace(
        first=SimpleNamespace(wait_for=AsyncMock(side_effect=PlaywrightTimeoutError("x")))
    )
    page = SimpleNamespace(locator=lambda _: stuck)
    with pytest.raises(UiSelectorDriftError):
        await MigratedComposer()._select_omni12_duration(page, pane, 8)
    assert slider.presses == []
