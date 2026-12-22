"""The clip editor's model and price on a real CSS engine (#1996).

The markup is reduced from a capture of flow.google.com's clip editor on 2026-12-13: the
model is a fixed chip with no menu, and the price is in a tooltip that opens on hovering
the submit button. Whether Flow still serves it is the e2e's question.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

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


@pytest.mark.asyncio
async def test_clip_editor_quote_and_label_catch_non_playwright_engine_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under Patchright, hover/read failures raise Patchright's own Error class (#2066)."""

    class _FakePatchrightError(Exception):
        pass

    class _FailingLocator:
        first = None

        def __init__(self) -> None:
            self.first = self

        async def count(self) -> int:
            return 0

        async def hover(self, **_kwargs: object) -> None:
            raise _FakePatchrightError("hover failed")

        async def inner_text(self, **_kwargs: object) -> str:
            raise _FakePatchrightError("read failed")

    class _FakeMouse:
        async def move(self, _x: int, _y: int) -> None:
            return None

    class _FakePage:
        mouse = _FakeMouse()

        def locator(self, _selector: str) -> _FailingLocator:
            return _FailingLocator()

    monkeypatch.setattr(ve, "retryable_engine_errors", lambda: (_FakePatchrightError,))
    fake_page: Any = _FakePage()
    assert await ve._read_clip_editor_quote(fake_page) is None  # pyright: ignore[reportPrivateUsage]
    assert await ve._read_label(fake_page, ".credit-quote") is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        ([("20 créditos", True), ("8 créditos", True)], None),
        ([("8 créditos", True), ("8 créditos", True)], 8),
        ([("20 créditos", False), ("8 créditos", True)], 8),
    ],
    ids=["distinct_visible_fails_closed", "same_visible_accepted", "hidden_label_ignored"],
)
async def test_clip_editor_quote_fails_closed_on_multiple_distinct_visible_quotes(
    labels: list[tuple[str, bool]], expected: int | None
) -> None:
    """#2066: more than one distinct visible quote reads as unreadable so credit caps refuse."""
    from gflow_cli.api.credit_cap import enforce_credit_cap
    from gflow_cli.errors import CreditCapExceededError

    class _Item:
        def __init__(self, text: str, visible: bool) -> None:
            self._text = text
            self._visible = visible

        async def hover(self, **_kwargs: object) -> None:
            return None

        async def is_visible(self) -> bool:
            return self._visible

        async def inner_text(self, **_kwargs: object) -> str:
            return self._text

    class _MultiLocator:
        def __init__(self, items: list[_Item]) -> None:
            self._items = items
            self.first = items[0]

        async def count(self) -> int:
            return len(self._items)

        def nth(self, index: int) -> _Item:
            return self._items[index]

    class _FakeMouse:
        async def move(self, _x: int, _y: int) -> None:
            return None

    class _FakePage:
        mouse = _FakeMouse()

        def locator(self, selector: str) -> _MultiLocator:
            if selector == ve.CLIP_EDITOR_SUBMIT:
                return _MultiLocator([_Item("arrow_forward", True)])
            if selector == ve.CLIP_EDITOR_OWN_CREDIT_LABEL:
                return _MultiLocator([_Item(text, visible) for text, visible in labels])
            assert selector == ve.CLIP_EDITOR_TOOLTIP_CREDIT_LABEL
            return _MultiLocator([])

    fake_page: Any = _FakePage()
    quoted = await ve._read_clip_editor_quote(fake_page)  # pyright: ignore[reportPrivateUsage]
    assert quoted == expected
    if expected is None:
        with pytest.raises(CreditCapExceededError):
            enforce_credit_cap(quoted=quoted, max_credits=100, route="test")


@pytest.mark.asyncio
async def test_foreign_tooltip_already_open_before_hover_returns_none_2066(page: Page) -> None:
    """#2066: a foreign tooltip already open before hover must not be read as the submit quote."""
    from gflow_cli.api.credit_cap import enforce_credit_cap
    from gflow_cli.errors import CreditCapExceededError

    foreign = (
        '<div role="tooltip" class="other-tooltip"><flow-credit-cost-label>'
        "<span>20 credits</span></flow-credit-cost-label></div>"
    )
    await page.set_content(FIXED_MODEL.replace('onmouseenter="quote()"', "") + foreign)

    quoted = await ve._read_clip_editor_quote(page)  # pyright: ignore[reportPrivateUsage]
    assert quoted is None
    with pytest.raises(CreditCapExceededError):
        enforce_credit_cap(quoted=quoted, max_credits=100, route="test")


@pytest.mark.asyncio
async def test_multiple_tooltips_appearing_after_hover_returns_none_2066(page: Page) -> None:
    """#2066: more than one tooltip appearing after hovering submit fails closed."""
    await page.set_content(
        FIXED_MODEL.replace('onmouseenter="quote()"', 'onmouseenter="quote(); quote()"')
    )

    assert await ve._read_clip_editor_quote(page) is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_clip_editor_own_label_keeps_returning_its_quote_2066(page: Page) -> None:
    """#2066: when the prompt box carries its own quote label, behaviour is unchanged."""
    html = (
        "<flow-edit-video-prompt-box>"
        "<flow-credit-cost-label><span>8 credits</span></flow-credit-cost-label>"
        "<flow-generate-icon-button><button type='submit'>arrow_forward</button>"
        "</flow-generate-icon-button>"
        "</flow-edit-video-prompt-box>"
    )
    await page.set_content(html)

    assert await ve._read_clip_editor_quote(page) == 8  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        ([("5-10 credits", True), ("8 credits", True)], None),
        ([("8 credits", True), ("5-10 credits", True)], None),
        ([("5-10 credits", False), ("8 credits", True)], 8),
    ],
    ids=["unparseable_first", "unparseable_second", "hidden_unparseable_ignored"],
)
async def test_read_label_counts_unparseable_visible_label_2066(
    page: Page, labels: list[tuple[str, bool]], expected: int | None
) -> None:
    """#2066: a visible quote label that parses to None beside a numeric one fails closed."""
    divs = "".join(
        f"<flow-credit-cost-label{'' if visible else ' hidden'}><span>{text}</span>"
        "</flow-credit-cost-label>"
        for text, visible in labels
    )
    await page.set_content(f"<flow-edit-video-prompt-box>{divs}</flow-edit-video-prompt-box>")

    assert (
        await ve._read_label(page, "flow-edit-video-prompt-box flow-credit-cost-label")  # pyright: ignore[reportPrivateUsage]
        == expected
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("saw_submit", [False, True])
async def test_edit_video_preparation_error_detail_tracks_submit_watch(
    monkeypatch: pytest.MonkeyPatch, saw_submit: bool
) -> None:
    """Preparation error wording matches `watch.seen()` when an engine error fires (#2066)."""
    from contextlib import asynccontextmanager, contextmanager

    from gflow_cli.api.video import EditVideoRequest
    from gflow_cli.errors import UiSelectorDriftError

    class _FakeEngineError(Exception):
        pass

    class _Watch:
        def __init__(self, _page: object, **_kw: object) -> None:
            pass

        def __enter__(self) -> _Watch:
            return self

        def __exit__(self, *_exc: object) -> None:
            return None

        def seen(self) -> bool:
            return saw_submit

    @contextmanager
    def _noop_ctx(*_a: object, **_kw: object):
        yield

    @asynccontextmanager
    async def _noop_async_ctx(*_a: object, **_kw: object):
        yield

    async def _noop_validate(*_a: object, **_kw: object) -> None:
        return None

    async def _boom(*_a: object, **_kw: object) -> Any:
        raise _FakeEngineError("control stuck")

    monkeypatch.setattr(ve, "SubmitWatch", _Watch)
    monkeypatch.setattr(ve, "overruled_by_stray_submit", _noop_ctx)
    monkeypatch.setattr(ve, "nothing_submitted", _noop_ctx)
    monkeypatch.setattr(ve, "holding_early_submits", _noop_async_ctx)
    monkeypatch.setattr(ve, "retryable_engine_errors", lambda: (_FakeEngineError,))
    monkeypatch.setattr(ve, "validate_edit_inputs", _noop_validate)
    monkeypatch.setattr(ve, "MigratedComposer", lambda **_kw: MagicMock())
    monkeypatch.setattr(ve, "_prepare_clip_editor_edit", _boom)

    req = EditVideoRequest(prompt="pan", source_media_id="00000000-0000-0000-0000-000000000001")
    with pytest.raises(UiSelectorDriftError) as caught:
        await ve.run_video_edit(
            page=MagicMock(),
            request=req,
            project_id="00000000-0000-0000-0000-000000000002",
            save=MagicMock(),
            poll_timeout_s=10.0,
            download=True,
            on_started=None,
        )
    if saw_submit:
        assert "a submit request was observed" in caught.value.detail
        assert "nothing was submitted" not in caught.value.detail
    else:
        assert "nothing was submitted" in caught.value.detail
