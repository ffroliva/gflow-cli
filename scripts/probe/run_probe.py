"""Probe live Flow for selector drift. $0 — navigate and read; it submits nothing.

The video model picker check (#622) briefly switches a settings pane in Image mode to
Video to read the picker, restores it, and compares the settings label before and after.

Auth is ONE cookie: __Secure-next-auth.session-token. Measured sufficient AT
MINT TIME; an aged token is unverified (spec §2.2), so exit 2 exists to keep an
expired credential from ever being reported as drift.

Exit: 0 clean · 1 drift · 2 infrastructure.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
from collections.abc import Sequence
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, async_playwright

from gflow_cli.api._engine import retryable_engine_errors
from gflow_cli.api.transports import mode_control
from gflow_cli.api.transports._mc_common import (
    MENU_ITEM,
    RADIO,
    READY_ANCHOR,
    VISIBLE_OVERLAY,
    _ligature,
    _visible_model_picker,
)
from gflow_cli.api.transports.drivers import factory
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.config import UiMode
from gflow_cli.errors import UiSelectorDriftError
from gflow_cli.flow_selectors import registry
from gflow_cli.flow_selectors.grading import Grade, Outcome, grade
from gflow_cli.flow_selectors.model import Selector

SESSION_COOKIE = "__Secure-next-auth.session-token"
_MENU_SURFACE = f"{VISIBLE_OVERLAY} [role='menu'], {VISIBLE_OVERLAY} {MENU_ITEM}"


class _PaneCloseError(Exception):
    """Raised when the picker menu was read, then closing the settings pane failed."""

    def __init__(self, offered: list[str], cause: Exception) -> None:
        super().__init__(str(cause))
        self.offered = offered
        self.cause = cause


_LABEL = {
    Grade.HIT: "ok",
    Grade.FALLBACK: "FALLBACK",
    Grade.AMBIGUOUS: "AMBIGUOUS",
    Grade.MISS: "DRIFT",
    Grade.EXPECTED_ABSENT: "n/a",
}


def _cell(outcome: Outcome) -> str:
    """FALLBACK names WHICH candidate held.

    `crop_control` carries six candidates; "a later one held" is not actionable
    without the index, and the index is what says how far down the cascade the
    page has drifted. Safe to publish — it is an ordinal, not a selector.
    """
    label = _LABEL[outcome.grade]
    if outcome.grade is Grade.FALLBACK:
        return f"{label}[{outcome.resolved_index}]"
    return label


def render_report(outcomes: list[Outcome]) -> str:
    """Publication-safe: keys, grades and candidate ordinals — never selectors or DOM."""
    lines = ["| selector | result |", "| --- | --- |"]
    lines += [f"| `{o.selector_key}` | {_cell(o)} |" for o in outcomes]
    bad = [o.selector_key for o in outcomes if o.is_failure]
    lines += ["", f"**{len(bad)} need attention**" if bad else "**0 need attention.**"]
    return "\n".join(lines)


# Known ZERO-CLICK alternate states. Neither is drift, and both hide the
# composer, so grading through them would report drift that did not happen.
#   mode_control.py:61-84  — an expanded chat sidebar "removes the classic
#                            composer entirely... no crop_* trigger AND no Agent pill"
#   ui_automation_video.py:149-153 — a chat panel "appears on some project opens
#                            and not others"; while up "the in-composer pill is
#                            NOT in the DOM at all"
# NOTE: mode_control.SIDEBAR_CLOSE_SELECTOR and
# ui_automation_video.AGENT_CHAT_PANEL_CLOSE_SELECTOR are BYTE-EQUAL — two names
# for one selector. Listing both would make the second entry unreachable. One
# scoped candidate plus the genuinely-different unscoped fallback, mirroring
# production's two-tier close: the edit_square scoping was #493's single point
# of failure, so relying on it alone would let a drifted scope disable this gate.
_ALTERNATE_STATE_CANDIDATES: tuple[str, ...] = (
    mode_control.SIDEBAR_CLOSE_SELECTOR,
    mode_control.SIDEBAR_CLOSE_FALLBACK_SELECTOR,
)
_ALTERNATE_STATE_LABEL = "expanded chat sidebar / agent chat panel"


async def alternate_state(page: Page) -> str | None:
    """Name the known alternate state the editor is in, if any.

    This is the difference between "the composer is gone because Google moved
    it" (drift, exit 1) and "the composer is gone because a panel is covering
    it" (inconclusive, exit 2). Three of the four registered selectors are
    absent in these states, so without this gate a cohort flap reads as drift.
    """
    for selector in _ALTERNATE_STATE_CANDIDATES:
        if await page.locator(selector).count():
            return _ALTERNATE_STATE_LABEL
    return None


async def resolve(page: Page, entries: Sequence[Selector], mode: UiMode) -> list[Outcome]:
    """Resolve each entry against the LIVE page and grade it.

    Against the live page, not a re-parsed copy: set_content() drops external
    CSS/JS and page.content() omits shadow roots, so a static round-trip is
    strictly lower fidelity than the page already open here.
    """
    results: list[Outcome] = []
    for entry in entries:
        index: int | None = None
        count = 0
        for i, candidate in enumerate(entry.candidates):
            count = await page.locator(candidate).count()
            if count:
                index = i
                break
        results.append(grade(entry, index, count, mode))
    return results


async def _is_model_menu_open(page: Page, button: Any) -> bool:
    """Detect whether the model menu actually mounted, without counting generic overlays."""
    engine_errors = retryable_engine_errors()
    with contextlib.suppress(*engine_errors):
        if await button.get_attribute("aria-expanded", timeout=1000) == "true":
            return True
    with contextlib.suppress(*engine_errors):
        return bool(await page.locator(_MENU_SURFACE).count())
    return False


async def read_video_model_menu(page: Page) -> list[str]:
    """The video model picker's entry texts (#622).

    Opens the settings pane once and the picker once, reads, and closes both with Escape.
    It never clicks a picker entry: selecting one changes the project's saved model. A
    pane in Image mode lists image models, so it is switched to Video for the read and
    switched back before the pane closes. :func:`check_video_model_menu` proves the
    settings label survived.
    """
    composer = MigratedComposer()
    pane = await composer._open_pane(page)  # noqa: SLF001 - the driver's own open
    checked = pane.locator(f"{RADIO}[aria-checked='true']").filter(has=_ligature(page, "image"))
    restore_image = bool(await checked.count())
    try:
        if restore_image:
            await composer._select(page, pane, axis="mode", lig="videocam")  # noqa: SLF001
        button = await _visible_model_picker(page, pane, what="model picker")
        await button.click(timeout=4000)
        items = page.locator(MENU_ITEM)
        try:
            await items.first.wait_for(state="visible", timeout=5000)
            offered = [t.strip() for t in await items.all_text_contents()]
        finally:
            # The menu closes first: left open it blocks the Image radio. Decide from the
            # picker trigger (`aria-expanded`) or mounted menu element rather than generic
            # `.cdk-overlay-pane` count, which fluctuates on unrelated toasts/tooltips (#1643).
            if await _is_model_menu_open(page, button):
                await page.keyboard.press("Escape")
                await asyncio.sleep(0.3)
        if restore_image:
            await composer._select(page, pane, axis="mode", lig="image")  # noqa: SLF001
    except BaseException:
        # As the driver's apply_video_settings: cleanup is best-effort here and never
        # replaces the error already travelling.
        if restore_image:
            with contextlib.suppress(Exception):
                await composer._select(page, pane, axis="mode", lig="image")  # noqa: SLF001
        await composer._close_pane(page, strict=False)  # noqa: SLF001
        raise
    try:
        await composer._close_pane(page, strict=True)  # noqa: SLF001
    except (UiSelectorDriftError, *retryable_engine_errors()) as exc:
        raise _PaneCloseError(offered, exc) from exc
    return offered


async def check_video_model_menu(page: Page) -> tuple[list[str] | None, list[Outcome]]:
    """Read the picker, then compare the settings label before and after on every path.

    Returns the offered texts (``None`` when the read failed so ``grade_menu`` marks
    entries as not evaluated rather than missing) and any failures: an unreadable picker
    is ``migrated.model_menu.picker``, a final pane-close failure (keeping the read) is
    ``migrated.model_menu.close``, and a label that changed or cannot be read back (a
    restore that failed) is ``migrated.model_menu.restore``.
    """
    trigger = page.locator(READY_ANCHOR).first
    before = (await trigger.text_content() or "").strip()
    engine_errors = retryable_engine_errors()  # patchright's classes are separate
    offered: list[str] | None = None
    failures: list[Outcome] = []
    try:
        offered = await read_video_model_menu(page)
    except _PaneCloseError as exc:
        offered = exc.offered
        print(f"model picker pane close failed: {type(exc.cause).__name__}: {exc.cause}")
        failures.append(Outcome("migrated.model_menu.close", Grade.MISS, None))
    except (UiSelectorDriftError, *engine_errors) as exc:
        print(f"model picker read failed: {type(exc).__name__}: {exc}")
        failures.append(Outcome("migrated.model_menu.picker", Grade.MISS, None))
    finally:
        try:
            after: str | None = (await trigger.text_content() or "").strip()
        except engine_errors:
            after = None
        print(f"settings label: before {before!r}, after {after!r}")
        if after != before:
            print("settings label changed: the Image-mode restore failed")
            failures.append(Outcome("migrated.model_menu.restore", Grade.MISS, None))
    return offered, failures


async def run(token: str, project_id: str, surface_key: str) -> int:
    surface = registry.SURFACES[surface_key]
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            ctx = await browser.new_context(
                viewport={"width": surface.viewport[0], "height": surface.viewport[1]}
            )
            await ctx.add_cookies(
                [
                    {
                        "name": SESSION_COOKIE,
                        "value": token,
                        "domain": "labs.google",
                        "path": "/",
                        "httpOnly": True,
                        "secure": True,
                        "sameSite": "Lax",
                    }
                ]
            )
            page = await ctx.new_page()
            try:
                await page.goto(
                    surface.url_template.format(locale="en", project_id=project_id),
                    wait_until="domcontentloaded",
                    timeout=90_000,
                )
            except PlaywrightError as exc:
                # A raw traceback is neither exit 1 nor exit 2, and its message
                # embeds the project id. Keep the contract intact.
                print(f"::error::navigation failed: {type(exc).__name__}")
                return 2
            # Base-state gate and arm detection in ONE poll, on production's own
            # indicator families (all six crop ratio variants for classic — never
            # candidates[0] alone, which misreads a 9:16 classic editor as agentic
            # and hides a drifted crop_control as EXPECTED_ABSENT forever).
            #
            # Deliberately NOT a bare `i.google-symbols` count: spec §2.2's
            # no-cookie arms (N1/N3) render 9 such icons, so a sign-in wall
            # passes an icons-only gate and every selector then grades MISS —
            # an expired token published as DRIFT, the exact conflation §2.3
            # forbids. An editor is recognizable only by its arm. Polling also
            # absorbs the ~1.25s indicator render lag factory.py documents,
            # which a one-shot detection misreads as AGENTIC.
            mode: UiMode | None = None
            for _ in range(25):
                if await factory._any_present(page, factory._CLASSIC_CROP_SELECTORS):  # noqa: SLF001
                    mode = UiMode.CLASSIC
                    break
                if await factory._any_present(page, factory.AGENTIC_INDICATOR_SELECTORS):  # noqa: SLF001
                    mode = UiMode.AGENTIC
                    break
                await page.wait_for_timeout(1000)
            if mode is None:
                # Expired token, missing project, or an unrecognizable page —
                # NOT drift. Never conflate them.
                print(
                    "::error::surface never presented a recognizable editor arm "
                    "(expired token, missing project, or unrecognized state)"
                )
                return 2
            blocked = await alternate_state(page)
            if blocked is not None:
                # NOT drift: a known cohort/load state hides the composer.
                print(f"::warning::editor is in a known alternate state ({blocked})")
                return 2
            outcomes = await resolve(page, registry.for_surface(surface_key), mode)
        finally:
            await browser.close()

    print(f"observed mode: {mode.value}")
    print(render_report(outcomes))
    return 1 if any(o.is_failure for o in outcomes) else 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--surface", default="editor", choices=sorted(registry.SURFACES))
    args = p.parse_args()
    token = os.environ.get("GFLOW_CI_SESSION_TOKEN", "")
    project = os.environ.get("GFLOW_CI_PROJECT_ID", "")
    if not token or not project:
        print("::error::GFLOW_CI_SESSION_TOKEN and GFLOW_CI_PROJECT_ID are required")
        return 2
    try:
        return asyncio.run(run(token, project, args.surface))
    except PlaywrightError as exc:
        # Launch/context/locator failures are infrastructure, not drift, and a
        # raw traceback would exit 1 — the drift code. Message text can embed
        # the target URL, so publish the class name only.
        print(f"::error::playwright failure: {type(exc).__name__}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
