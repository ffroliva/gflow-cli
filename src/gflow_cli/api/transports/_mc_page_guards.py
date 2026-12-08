"""Page-life guards for Flow's late overlays: the bonus-credit promo and the changelog."""

from __future__ import annotations

import weakref
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import structlog

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from playwright.async_api import Page

log = structlog.get_logger(__name__)

#: The close control of Flow's bonus-credit promo, which renders over the projects page
#: after it settles and returns on every load (#1557). Never its claim or no-thanks
#: buttons: either answers for the account.
#: docs/superpowers/spikes/2026-11-27-out-of-credits-state.md
PROMO_DIALOG_CLOSE = "flow-g1-promo-dialog button.close-button"
#: The dismiss button of Flow's "What's new" dialog (#1933), which can open after the
#: editor gate has looked. Its other button opens the changelog list and leaves the
#: project, so the anchor is the CDK's initial-focus attribute, not position or label.
#: Measured 2026-12-08: `mat-dialog-container#changelog-dialog`, two buttons, no close
#: icon, shown once per account per release (scripts/dev/spike_1933_changelog_dialog.py).
CHANGELOG_DISMISS = "#changelog-dialog button[cdkfocusinitial]"


async def _close_promo(close: Any) -> None:
    try:
        await close.click(timeout=3000)
        log.info("migrated.promo_dismissed", issue_ref="#1557")
    except Exception as e:  # noqa: BLE001 - best-effort; the blocked click reports it
        log.warning("migrated.promo_not_dismissed", error=str(e)[:200], issue_ref="#1557")


async def _dismiss_changelog(dismiss: Any) -> None:
    try:
        await dismiss.click(timeout=3000)
        log.info("migrated.changelog_dismissed", issue_ref="#1933")
    except Exception as e:  # noqa: BLE001 - best-effort; the blocked click reports it
        log.warning("migrated.changelog_not_dismissed", error=str(e)[:200], issue_ref="#1933")


#: The overlay handlers each page holds for its life (#1641), per selector, so a failed
#: install retries only the handlers that are missing.
_PROMO_GUARDED: weakref.WeakKeyDictionary[Any, set[str]] = weakref.WeakKeyDictionary()


async def guard_promo(page: Page) -> None:
    """Dismiss the promo or the changelog whenever either covers a click, for the page's
    life (#1641, #1933).

    Both render after the page settles, after a one-shot dismissal has already looked,
    so the handlers stay installed and Playwright runs one whenever its overlay is up
    before (or while retrying) an action. Installed once per page: a second registration
    of the same locator would run the handler twice. Best-effort: a guard that cannot
    install is logged, and the blocked click reports the overlay.
    """
    installed = _PROMO_GUARDED.setdefault(page, set())
    for selector, handler in (
        (PROMO_DIALOG_CLOSE, _close_promo),
        (CHANGELOG_DISMISS, _dismiss_changelog),
    ):
        if selector in installed:
            continue
        try:
            # no_wait_after: a dismissal that fails must not hold every later action
            # waiting for the overlay to hide; the blocked action reports the occluder.
            await page.add_locator_handler(
                page.locator(selector).first, handler, no_wait_after=True
            )
        except Exception as e:  # noqa: BLE001 - best-effort; never the failure itself
            log.warning("migrated.promo_guard_failed", error=str(e)[:200], issue_ref="#1641")
            return
        installed.add(selector)


@asynccontextmanager
async def promo_dismissed(page: Page) -> AsyncGenerator[None]:
    """The promo guard around a block that clicks (#1557); it stays for the page's life.

    Removing it on exit would remove a guard the editor gate installed, and the promo
    returns on every load anyway (#1641).
    """
    await guard_promo(page)
    yield
