"""The clip editor's model and price on a real CSS engine (#1996).

The markup is reduced from a capture of flow.google.com's clip editor on 2026-12-13: the
model is a fixed chip with no menu, and the price is in a tooltip that opens on hovering
the submit button. Whether Flow still serves it is the e2e's question.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from gflow_cli.api.transports import migrated_video_edit as ve
from gflow_cli.api.video import VideoModel
from gflow_cli.errors import ConfigurationError

if TYPE_CHECKING:
    from playwright.async_api import Page

FIXED_MODEL = """
<flow-edit-video-prompt-box>
  <button class="settings-trigger-button" hidden=""><span>8s</span></button>
  <mat-icon class="model-chip-icon">pen_magic</mat-icon><span>Omni 1.2 Flash</span>
  <flow-generate-icon-button>
    <button type="submit" onmouseenter="quote()">arrow_forward</button>
  </flow-generate-icon-button>
</flow-edit-video-prompt-box>
<script>
  function quote() {
    document.body.insertAdjacentHTML("beforeend",
      '<div role="tooltip" class="credit-cost-tooltip"><flow-credit-cost-label>'
      + '<span>A geração vai usar <a href="#">8 créditos</a></span>'
      + '</flow-credit-cost-label></div>');
  }
</script>
"""


@pytest.mark.asyncio
async def test_a_fixed_model_chip_that_matches_the_request_is_accepted(page: Page) -> None:
    await page.set_content(FIXED_MODEL)

    await ve._select_clip_editor_model(page, VideoModel.OMNI_1_2_FLASH)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_a_model_the_chip_does_not_name_is_refused(page: Page) -> None:
    await page.set_content(FIXED_MODEL)

    with pytest.raises(ConfigurationError, match="Omni 1.2 Flash"):
        await ve._select_clip_editor_model(page, VideoModel.OMNI_FLASH)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_the_quote_is_read_from_the_submit_tooltip(page: Page) -> None:
    await page.set_content(FIXED_MODEL)

    assert await ve._read_clip_editor_quote(page) == 8  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_no_quote_anywhere_reads_as_unknown(page: Page) -> None:
    await page.set_content(FIXED_MODEL.replace('onmouseenter="quote()"', ""))

    assert await ve._read_clip_editor_quote(page) is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_a_tooltip_missed_on_the_first_hover_opens_on_the_next_read(page: Page) -> None:
    # The pointer must leave the button, or a second hover fires no mouseenter.
    await page.set_content(
        FIXED_MODEL.replace(
            'onmouseenter="quote()"', 'onmouseenter="if (window.seen) quote(); window.seen = 1"'
        )
    )
    assert await ve._read_clip_editor_quote(page) is None  # pyright: ignore[reportPrivateUsage]

    assert await ve._read_clip_editor_quote(page) == 8  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_a_submit_that_cannot_be_hovered_reads_as_unknown(page: Page) -> None:
    # Unknown makes a cap refuse, so a missing button must not raise or guess.
    await page.set_content(FIXED_MODEL.replace("flow-generate-icon-button", "div"))

    assert await ve._read_clip_editor_quote(page) is None  # pyright: ignore[reportPrivateUsage]
