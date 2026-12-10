"""Page-life guards for Flow's late overlays: the bonus-credit promo and the changelog."""

from __future__ import annotations

import re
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


async def _click_overlay(target: Any, *, ok_event: str, fail_event: str, issue_ref: str) -> bool:
    try:
        await target.click(timeout=3000)
        log.info(ok_event, issue_ref=issue_ref)
    except Exception as e:  # noqa: BLE001 - best-effort; the blocked click reports it
        log.warning(fail_event, error=str(e)[:200], issue_ref=issue_ref)
        return False
    return True


async def _close_promo(close: Any) -> None:
    await _click_overlay(
        close,
        ok_event="migrated.promo_dismissed",
        fail_event="migrated.promo_not_dismissed",
        issue_ref="#1557",
    )


async def _dismiss_changelog(dismiss: Any) -> None:
    await _click_overlay(
        dismiss,
        ok_event="migrated.changelog_dismissed",
        fail_event="migrated.changelog_not_dismissed",
        issue_ref="#1933",
    )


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


async def _dismiss_visible(
    page: Page, selector: str, *, ok_event: str, fail_event: str, issue_ref: str
) -> bool:
    loc = page.locator(selector).first
    if await loc.count() and await loc.is_visible():
        return await _click_overlay(
            loc, ok_event=ok_event, fail_event=fail_event, issue_ref=issue_ref
        )
    return False


async def dismiss_late_overlays(page: Page) -> bool:
    """Dismiss any visible changelog or promo dialog that stole focus (#1939)."""
    dismissed = False
    specs = (
        (
            CHANGELOG_DISMISS,
            "migrated.changelog_dismissed",
            "migrated.changelog_not_dismissed",
            "#1933",
        ),
        (PROMO_DIALOG_CLOSE, "migrated.promo_dismissed", "migrated.promo_not_dismissed", "#1557"),
    )
    for selector, ok_event, fail_event, issue_ref in specs:
        try:
            if await _dismiss_visible(
                page, selector, ok_event=ok_event, fail_event=fail_event, issue_ref=issue_ref
            ):
                dismissed = True
        except Exception as e:  # noqa: BLE001 - best-effort; final read verifies prompt
            log.warning("migrated.overlay_dismiss_failed", selector=selector, error=str(e)[:200])
    return dismissed


async def _read_prompt_state(
    page: Page, selector: str, *, chip_selectors: str = ""
) -> tuple[str, str | None]:
    """Return ``("ok", text)``, ``("missing", None)``, or ``("unavailable", None)``."""
    if not callable(getattr(page, "evaluate", None)):
        return "unavailable", None
    raw: Any = await page.evaluate(PROMPT_TEXT_JS, [selector, chip_selectors])
    if isinstance(raw, dict) and "found" in raw:
        data = cast("dict[str, Any]", raw)
        if data["found"] is False:
            return "missing", None
        text: Any = data.get("text")
        if data["found"] is True and isinstance(text, str):
            return "ok", text
        return "unavailable", None
    if isinstance(raw, str):
        return "ok", raw
    return "unavailable", None


async def read_prompt_text(page: Page, selector: str, *, chip_selectors: str = "") -> str | None:
    """Return raw text held by *selector* (chips excluded), or ``None`` when unreadable."""
    state, text = await _read_prompt_state(page, selector, chip_selectors=chip_selectors)
    return text if state == "ok" else None


def _expected_prompt(prompt: str, raw_before: str | None, *, append: bool) -> str:
    if not append or not raw_before:
        return " ".join(prompt.split())
    return " ".join(f"{raw_before}{prompt}".split())


def _token_prefix_end(prompt: str, tail_norm: str) -> int | None:
    """Index in original *prompt* right after *tail_norm*'s non-whitespace tokens, or ``None``."""
    tail_tokens = tail_norm.split()
    prompt_tokens = list(re.finditer(r"\S+", prompt))
    if not tail_tokens or len(tail_tokens) > len(prompt_tokens):
        return None
    if any(prompt_tokens[i].group(0) != tail_tokens[i] for i in range(len(tail_tokens) - 1)):
        return None
    last_tok = prompt_tokens[len(tail_tokens) - 1]
    if not last_tok.group(0).startswith(tail_tokens[-1]):
        return None
    return last_tok.start() + len(tail_tokens[-1])


def _remaining_append_text(prompt: str, raw_before: str | None, raw_after: str) -> str:
    """Return the missing suffix of *prompt* when appending after mention chips (#1939)."""
    raw_b = raw_before or ""
    before_norm = " ".join(raw_b.split())
    after_norm = " ".join(raw_after.split())
    if raw_after == raw_b or after_norm == before_norm:
        return prompt
    if raw_after.startswith(raw_b) and prompt.startswith(raw_tail := raw_after[len(raw_b) :]):
        return prompt[len(raw_tail) :]
    if before_norm and not after_norm.startswith(before_norm):
        return ""
    tail_norm = after_norm[len(before_norm) :].lstrip() if before_norm else after_norm
    if (end_idx := _token_prefix_end(prompt, tail_norm)) is None:
        return ""
    trailing_ws = raw_after[len(raw_after.rstrip()) :]
    if trailing_ws and prompt[end_idx:].startswith(trailing_ws):
        end_idx += len(trailing_ws)
    elif trailing_ws and prompt[end_idx : end_idx + 1].isspace():
        end_idx += 1
    return prompt[end_idx:]


async def insert_prompt_text(
    page: Page,
    prompt: str,
    *,
    selector: str,
    append: bool = False,
    chip_selectors: str = "",
    caret_to_end_js: str | None = None,
    refocus: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Insert *prompt* and recover once if a late overlay stole keyboard focus (#1939)."""
    raw_before = (
        await read_prompt_text(page, selector, chip_selectors=chip_selectors) if append else None
    )
    await page.keyboard.insert_text(prompt)
    state, raw_after = await _read_prompt_state(page, selector, chip_selectors=chip_selectors)
    if state == "unavailable":
        return
    expected = _expected_prompt(prompt, raw_before, append=append)
    if state == "ok" and " ".join((raw_after or "").split()) == expected:
        return

    dismissed = await dismiss_late_overlays(page)
    if refocus is not None:
        await refocus()
    else:
        await page.locator(selector).first.click(timeout=5000)

    if not append:
        await page.keyboard.press("ControlOrMeta+a")
        await page.keyboard.press("Backspace")
        await page.keyboard.insert_text(prompt)
    else:
        if caret_to_end_js is not None:
            await page.evaluate(caret_to_end_js, selector)
        to_type = (
            _remaining_append_text(prompt, raw_before, raw_after)
            if state == "ok" and raw_after is not None
            else prompt
        )
        if to_type:
            await page.keyboard.insert_text(to_type)

    final_state, final_raw = await _read_prompt_state(page, selector, chip_selectors=chip_selectors)
    final_held = " ".join((final_raw or "").split())
    if final_state == "ok" and final_held == expected:
        log.info(
            "migrated.prompt_typing_recovered",
            selector=selector,
            overlay_dismissed=dismissed,
            append=append,
            issue_ref="#1939",
        )
        return
    detail_state = (
        "was not found in DOM" if final_state == "missing" else f"holds {final_held[:80]!r}"
    )
    raise UiSelectorDriftError(
        detail=(
            f"migrated host: prompt box ({selector}) {detail_state} instead of "
            "the requested prompt after focus recovery (host=migrated)"
        ),
    )
