"""Page-life guards for Flow's late overlays: the promo, the changelog and the home tour."""

from __future__ import annotations

import unicodedata
import weakref
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

import structlog

from gflow_cli.errors import UiSelectorDriftError

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable

    from playwright.async_api import Page

log = structlog.get_logger(__name__)

#: Read a ProseMirror prompt box's own text without touching attached mention/media chips.
#: Queries live DOM so ancestor-scoped chip selectors (e.g. `flow-edit-video-prompt-box
#: .mention-chip`) still match, preserves block/`<br>` newlines (#1939), and reports
#: `found: false` so a missing editor never looks like an unavailable readback.
PROMPT_TEXT_JS = r"""([sel, chips]) => {
  const box = document.querySelector(sel);
  if (!box) return { found: false, text: null };
  const skip = chips ? new Set(box.querySelectorAll(chips)) : null;
  const blocks = new Set([
    "P", "DIV", "LI", "BLOCKQUOTE", "PRE", "H1", "H2", "H3", "H4", "H5", "H6",
  ]);
  const lines = [];
  let cur = "";
  const flush = () => { if (cur !== "") { lines.push(cur); cur = ""; } };
  const walk = (node) => {
    if (skip && skip.has(node)) return;
    if (node.nodeType === 3) { cur += node.nodeValue || ""; return; }
    if (node.nodeType !== 1) return;
    if (node.tagName === "BR") { lines.push(cur); cur = ""; return; }
    const isBlock = blocks.has(node.tagName);
    if (isBlock) flush();
    for (const child of node.childNodes) walk(child);
    if (isBlock) flush();
  };
  for (const child of box.childNodes) walk(child);
  flush();
  return { found: true, text: lines.join("\n") };
}"""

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
#: The Skip button of flow.google.com's home walkthrough, a three-step tour in the CDK
#: overlay whose full-viewport `.walkthrough-click-shield` takes the Projects tab click, so
#: the New project button never renders and a create ends in exit 23. Its two action
#: buttons carry no ARIA label: Next is tonal (`flow-button-secondary`), Skip is
#: `flow-button-transparent`, so the anchor is the button style, never the label. Measured
#: 2026-12-16 on step 1 of 3, the step every load opens on
#: (scripts/dev/spike_home_walkthrough.py).
HOME_WALKTHROUGH_SKIP = (
    "flow-home-walkthrough-card .walkthrough-actions button.flow-button-transparent"
)
#: Where Flow records that the home walkthrough ended: "true" after Skip, "false" while it
#: is unseen. Until it reads "true", every load of the home opens the tour after a few
#: seconds and switches the home to the quick-flows tab, even from the projects tab, which
#: takes the New project button away from a create already waiting for it (2026-12-16).
HOME_WALKTHROUGH_SEEN_KEY = "flow-home-walkthrough-seen"
_MARK_WALKTHROUGH_SEEN_JS = (
    "if (location.hostname === 'flow.google.com') "
    f"localStorage.setItem('{HOME_WALKTHROUGH_SEEN_KEY}', 'true');"
)


async def _click_overlay(target: Any, *, ok_event: str, fail_event: str, issue_ref: str) -> bool:
    try:
        await target.click(timeout=3000)
        log.info(ok_event, issue_ref=issue_ref)
    except Exception as e:  # noqa: BLE001 - best-effort; the blocked click reports it
        log.warning(fail_event, error=str(e)[:200], issue_ref=issue_ref)
        return False
    return True


async def _close_promo(close: Any) -> bool:
    return await _click_overlay(
        close,
        ok_event="migrated.promo_dismissed",
        fail_event="migrated.promo_not_dismissed",
        issue_ref="#1557",
    )


async def _dismiss_changelog(dismiss: Any) -> bool:
    return await _click_overlay(
        dismiss,
        ok_event="migrated.changelog_dismissed",
        fail_event="migrated.changelog_not_dismissed",
        issue_ref="#1933",
    )


async def _skip_walkthrough(skip: Any) -> bool:
    return await _click_overlay(
        skip,
        ok_event="migrated.walkthrough_skipped",
        fail_event="migrated.walkthrough_not_skipped",
        issue_ref="home-walkthrough",
    )


#: Pages that already carry the walkthrough mark, so a shared page gets one init script.
_WALKTHROUGH_MARKED: weakref.WeakSet[Any] = weakref.WeakSet()


async def mark_home_walkthrough_seen(page: Page) -> None:
    """Record the home walkthrough as ended before Flow's home loads on ``page``.

    The same value Skip stores, written by an init script so it is in place before Flow
    reads it, on flow.google.com only. Without it the tour can open after the projects tab
    was selected and switch the home away from it, with nothing clicked for the Skip guard
    to act on. Call before navigating. If Flow renames the key, the Skip guard still closes
    a tour that is up at the tab click, but cannot bring the projects tab back after one
    that opens later. Best-effort, like the guards: a mark that cannot install is logged."""
    if page in _WALKTHROUGH_MARKED:
        return
    try:
        await page.add_init_script(_MARK_WALKTHROUGH_SEEN_JS)
    except Exception as e:  # noqa: BLE001 - best-effort; the Skip guard still covers it
        log.warning("migrated.walkthrough_mark_failed", error=str(e)[:200])
        return
    _WALKTHROUGH_MARKED.add(page)


#: The overlay handlers each page holds for its life (#1641), per selector, so a failed
#: install retries only the handlers that are missing.
_PROMO_GUARDED: weakref.WeakKeyDictionary[Any, set[str]] = weakref.WeakKeyDictionary()


async def guard_promo(page: Page) -> None:
    """Dismiss the promo, the changelog or the home walkthrough whenever one covers a
    click, for the page's life (#1641, #1933).

    Each renders after the page settles, after a one-shot dismissal has already looked,
    so the handlers stay installed and Playwright runs one whenever its overlay is up
    before (or while retrying) an action. Installed once per page: a second registration
    of the same locator would run the handler twice. Best-effort: a guard that cannot
    install is logged, and the blocked click reports the overlay.
    """
    installed = _PROMO_GUARDED.setdefault(page, set())
    for selector, handler in (
        (PROMO_DIALOG_CLOSE, _close_promo),
        (CHANGELOG_DISMISS, _dismiss_changelog),
        (HOME_WALKTHROUGH_SKIP, _skip_walkthrough),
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


async def dismiss_late_overlays(page: Page) -> bool:
    """Dismiss any visible changelog or promo dialog that stole focus (#1939)."""
    dismissed = False
    for selector, dismiss in (
        (CHANGELOG_DISMISS, _dismiss_changelog),
        (PROMO_DIALOG_CLOSE, _close_promo),
    ):
        try:
            loc = page.locator(selector).first
            if await loc.count() and await loc.is_visible() and await dismiss(loc):
                dismissed = True
        except Exception as e:  # noqa: BLE001 - best-effort; final read verifies prompt
            log.warning("migrated.overlay_dismiss_failed", selector=selector, error=str(e)[:200])
    return dismissed


async def _read_prompt_state(
    page: Page, selector: str, *, chip_selectors: str = ""
) -> tuple[str, str | None]:
    """Return ``("ok", text)``, ``("missing", None)``, or ``("unavailable", None)``."""
    raw: Any = await page.evaluate(PROMPT_TEXT_JS, [selector, chip_selectors])
    if isinstance(raw, dict) and "found" in raw:
        data = cast("dict[str, Any]", raw)
        if data["found"] is False:
            return "missing", None
        text: Any = data.get("text")
        if data["found"] is True and isinstance(text, str):
            return "ok", text
        return "unavailable", None
    return "unavailable", None


async def read_prompt_text(page: Page, selector: str, *, chip_selectors: str = "") -> str | None:
    """Return raw text held by *selector* (chips excluded), or ``None`` when unreadable."""
    state, text = await _read_prompt_state(page, selector, chip_selectors=chip_selectors)
    return text if state == "ok" else None


def normalize_prompt(text: str | None) -> str:
    """Collapse whitespace and drop invisible format characters (zero-width spaces, joiners,
    soft hyphens), which ``str.split`` keeps and an editor may leave in its text."""
    visible = "".join(c for c in (text or "") if unicodedata.category(c) != "Cf")
    return " ".join(visible.split())


def _drift(selector: str, state: str, held: str | None) -> UiSelectorDriftError:
    where = (
        "was not found in DOM" if state == "missing" else f"holds {normalize_prompt(held)[:80]!r}"
    )
    return UiSelectorDriftError(
        detail=(
            f"migrated host: prompt box ({selector}) {where} instead of "
            "the requested prompt (host=migrated)"
        ),
    )


async def insert_prompt_text(
    page: Page,
    prompt: str,
    *,
    selector: str,
    chip_selectors: str = "",
    caret_to_end_js: str | None = None,
    refocus: Callable[[], Awaitable[None]] | None = None,
    replace: bool = False,
) -> None:
    """Insert *prompt* and retype it once if a late overlay stole keyboard focus (#1939).

    ``keyboard.insert_text`` is one ``Input.insertText`` call, so the text lands whole or not
    at all: the retry runs only when the box still holds what it held before. It never clears
    the box, so attached chips and frames stay, unless *replace* says the caller has just
    cleared it: then the box must hold the prompt alone, and the retry clears it again, since
    a dialog that took focus before the clear kept the old text too, and the prompt may have
    landed after it.
    """
    before = await read_prompt_text(page, selector, chip_selectors=chip_selectors)
    expected = normalize_prompt(prompt if replace else f"{before or ''}{prompt}")
    await page.keyboard.insert_text(prompt)
    state, after = await _read_prompt_state(page, selector, chip_selectors=chip_selectors)
    if state == "unavailable" or (state == "ok" and normalize_prompt(after) == expected):
        return
    # Outside replace mode, text that did land must not be typed a second time.
    if state == "missing" or (not replace and normalize_prompt(after) != normalize_prompt(before)):
        raise _drift(selector, state, after)

    dismissed = await dismiss_late_overlays(page)
    if refocus is not None:
        await refocus()
    else:
        await page.locator(selector).first.click(timeout=5000)
    if replace:
        await page.keyboard.press("ControlOrMeta+a")
        await page.keyboard.press("Backspace")
    if caret_to_end_js is not None:
        await page.evaluate(caret_to_end_js, selector)
    await page.keyboard.insert_text(prompt)

    state, after = await _read_prompt_state(page, selector, chip_selectors=chip_selectors)
    if state == "unavailable" or (state == "ok" and normalize_prompt(after) == expected):
        log.info(
            "migrated.prompt_typing_recovered",
            selector=selector,
            overlay_dismissed=dismissed,
            issue_ref="#1939",
        )
        return
    raise _drift(selector, state, after)


MIGRATED_NAV_TIMEOUT_MS = 45_000


async def goto_migrated(
    page: Page,
    target: str,
    *,
    at: str,
    page_label: str,
    no_write_note: str,
) -> None:
    """Navigate *page* to *target* with typed timeout, landing, and network errors (#1928)."""
    from gflow_cli.api._engine import retryable_engine_errors  # noqa: PLC0415 - import cycle
    from gflow_cli.api._flow_session import (  # noqa: PLC0415 - import cycle
        _is_target_closed,  # pyright: ignore[reportPrivateUsage]
    )
    from gflow_cli.api.transports._common import (  # noqa: PLC0415 - import cycle
        raise_if_known_landing,
        safe_page_url,
    )
    from gflow_cli.errors import (  # noqa: PLC0415
        BrowserSessionClosedError,
        GFlowError,
        NetworkError,
        TransportTimeoutError,
    )

    before = getattr(page, "url", "")
    try:
        try:
            await page.goto(target, wait_until="domcontentloaded", timeout=MIGRATED_NAV_TIMEOUT_MS)
        except retryable_engine_errors() as exc:
            if _is_target_closed(exc):
                raise BrowserSessionClosedError(
                    f"The browser closed while loading {page_label}; {no_write_note}",
                    remediation_hint="Re-run the command; nothing was created or charged.",
                    charged="no",
                    retryable=True,
                ) from exc
            # A pooled page may already sit on a landing page: only a URL this navigation
            # reached says anything about this request.
            if getattr(page, "url", "") != before:
                await raise_if_known_landing(page, requested=target, at=at)
            if type(exc).__name__ == "TimeoutError":
                raise TransportTimeoutError(
                    detail=(
                        f"{page_label} did not load in time "
                        f"({safe_page_url(page.url)}); {no_write_note}"
                    ),
                    route=at,
                    remediation_hint="Re-run the command; nothing was created or charged.",
                    charged="no",
                    retryable=True,
                ) from exc
            raise NetworkError(
                detail=(
                    f"Browser navigation to {page_label} failed "
                    f"({type(exc).__name__}); {no_write_note}"
                ),
                route=at,
                remediation_hint="Check connectivity and re-run; nothing was created or charged.",
                charged="no",
                retryable=True,
            ) from exc
    except GFlowError as typed:
        typed.pre_submit_navigation = True
        raise
