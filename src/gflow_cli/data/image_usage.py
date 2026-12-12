"""Images gflow generated per Flow daily-limit pool, with the estimated reset (#2000).

Flow resets a pool's limit 24 hours after the first generation with that pool, so windows
chain: a generation at or after the reset opens the next one
(https://support.google.com/flow/answer/16729550).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from gflow_cli.api.image import Model

_RESET_AFTER = timedelta(hours=24)

# A model that is not listed is its own pool, named by its id.
_POOLS: dict[str, str] = {
    Model.BELUGA_THINKING_MED.value: "Nano Banana 3",
    Model.NARWHAL.value: "Nano Banana 2.1 & 2 Lite",
    Model.HARBOR_SEAL.value: "Nano Banana 2.1 & 2 Lite",
    Model.GEM_PIX_2.value: "Nano Banana Pro",
}


@dataclass(frozen=True)
class ImageEvent:
    """The images one generation saved."""

    profile: str
    model: str
    at: datetime
    images: int


@dataclass(frozen=True)
class UsageWindow:
    """One pool's current 24-hour window on one profile."""

    profile: str
    pool: str
    images: int
    first_use: datetime
    resets_at: datetime


def pool_of(model: str) -> str:
    """The limit pool ``model`` draws from."""
    return _POOLS.get(model, model)


def current_windows(events: Iterable[ImageEvent], *, now: datetime) -> list[UsageWindow]:
    """The windows still open at ``now``, ordered by profile and pool."""
    windows: dict[tuple[str, str], UsageWindow] = {}
    for event in sorted(events, key=lambda e: e.at):
        pool = pool_of(event.model)
        window = windows.get((event.profile, pool))
        if window is None or event.at >= window.resets_at:
            window = UsageWindow(event.profile, pool, 0, event.at, event.at + _RESET_AFTER)
        windows[event.profile, pool] = replace(window, images=window.images + event.images)
    return [window for _, window in sorted(windows.items()) if now < window.resets_at]
