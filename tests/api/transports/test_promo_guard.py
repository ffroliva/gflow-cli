"""#1641: the bonus-credit promo opens after the editor gate's one-shot dialog check."""

from __future__ import annotations

from typing import Any

from gflow_cli.api.transports import _mc_common as mc
from gflow_cli.api.transports._mc_editor_gate import EditorGateMixin, clear_overlays
from gflow_cli.api.transports._mc_page_guards import HOME_WALKTHROUGH_SKIP


class _Loc:
    def __init__(self, page: _Page, sel: str) -> None:
        self.page = page
        self.sel = sel

    @property
    def first(self) -> _Loc:
        return self

    async def is_visible(self) -> bool:
        return False  # no dialog when the gate looks: the promo comes later

    async def click(self, **_: Any) -> None:
        self.page.clicked.append(self.sel)


class _Page:
    def __init__(self) -> None:
        self.handlers: dict[str, list[Any]] = {}
        self.clicked: list[str] = []
        self.add_raises = False
        self.raise_on: str | None = None
        self.handler_kwargs: list[dict[str, Any]] = []

    def locator(self, sel: str) -> _Loc:
        return _Loc(self, sel)

    async def add_locator_handler(self, locator: _Loc, handler: Any, **kw: Any) -> None:
        self.handler_kwargs.append(kw)
        if self.add_raises or locator.sel == self.raise_on:
            raise RuntimeError("page closed")
        self.handlers.setdefault(locator.sel, []).append(handler)

    async def remove_locator_handler(self, locator: _Loc) -> None:
        self.handlers.pop(locator.sel, None)

    async def promo_appears(self) -> None:
        """What Playwright does when the promo covers an action: run its handlers."""
        for handler in self.handlers.get(mc.PROMO_DIALOG_CLOSE, []):
            await handler(self.locator(mc.PROMO_DIALOG_CLOSE))


async def test_a_promo_that_opens_after_the_gate_is_closed() -> None:
    page = _Page()
    await EditorGateMixin._dismiss_dialog(page)  # type: ignore[arg-type]

    await page.promo_appears()

    assert page.clicked == [mc.PROMO_DIALOG_CLOSE]


async def test_a_changelog_that_opens_after_the_gate_is_dismissed_by_its_focus_button() -> None:
    # #1933: the "What's new" dialog opens after the gate looked. Its other button
    # ("View all changelogs") navigates away, so only the focus-initial one may be clicked.
    page = _Page()
    await EditorGateMixin._dismiss_dialog(page)  # type: ignore[arg-type]

    guarded = [sel for sel in page.handlers if sel.startswith("#changelog-dialog")]
    assert guarded == ["#changelog-dialog button[cdkfocusinitial]"]
    for handler in page.handlers[guarded[0]]:
        await handler(page.locator(guarded[0]))
    assert page.clicked == guarded


async def test_a_close_that_fails_does_not_hold_later_actions() -> None:
    # Playwright otherwise waits, after the handler, for the promo to hide before every
    # action: a failed close would stall the page instead of naming the occluder.
    page = _Page()
    await mc.guard_promo(page)  # type: ignore[arg-type]

    assert page.handler_kwargs == [{"no_wait_after": True}] * 3


async def test_a_failed_second_install_retries_only_the_missing_handler() -> None:
    page = _Page()
    page.raise_on = "#changelog-dialog button[cdkfocusinitial]"
    await mc.guard_promo(page)  # type: ignore[arg-type]
    page.raise_on = None
    await mc.guard_promo(page)  # type: ignore[arg-type]

    assert {sel: len(h) for sel, h in page.handlers.items()} == {
        mc.PROMO_DIALOG_CLOSE: 1,
        "#changelog-dialog button[cdkfocusinitial]": 1,
        HOME_WALKTHROUGH_SKIP: 1,
    }


async def test_the_guard_is_installed_once_per_page() -> None:
    page = _Page()
    await EditorGateMixin._dismiss_dialog(page)  # type: ignore[arg-type]
    await clear_overlays(page)  # type: ignore[arg-type]

    assert len(page.handlers[mc.PROMO_DIALOG_CLOSE]) == 1


async def test_a_scoped_promo_block_leaves_the_page_guard_in_place() -> None:
    page = _Page()
    await mc.guard_promo(page)  # type: ignore[arg-type]

    async with mc.promo_dismissed(page):  # type: ignore[arg-type]
        pass

    assert len(page.handlers[mc.PROMO_DIALOG_CLOSE]) == 1


async def test_a_scoped_promo_block_installs_the_page_guard() -> None:
    page = _Page()

    async with mc.promo_dismissed(page):  # type: ignore[arg-type]
        pass
    await mc.guard_promo(page)  # type: ignore[arg-type]

    assert len(page.handlers[mc.PROMO_DIALOG_CLOSE]) == 1


async def test_a_guard_that_cannot_install_is_logged_and_retried_next_time(
    install_log_capture: Any,
) -> None:
    page = _Page()
    page.add_raises = True
    await EditorGateMixin._dismiss_dialog(page)  # type: ignore[arg-type]

    assert any(e["event"] == "migrated.promo_guard_failed" for e in install_log_capture.entries)
    page.add_raises = False
    await EditorGateMixin._dismiss_dialog(page)  # type: ignore[arg-type]
    assert len(page.handlers[mc.PROMO_DIALOG_CLOSE]) == 1
