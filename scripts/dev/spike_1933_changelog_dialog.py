r"""When does Flow's "What's new" changelog dialog open, and what dismisses it? ($0, #1933)

An upload through the migrated composer intermittently timed out on the toolbar Add
media click: a ``#changelog-dialog`` opened after the editor gate had finished, and its
backdrop took the click. This probe answers, on one profile:

* when the dialog appears relative to the editor's ready anchor
  (``.settings-trigger-button``), polled every 200 ms for ``--watch`` seconds per load;
* its structure: tags, roles, ids, ligatures, links (hrefs) and buttons - recorded so
  the dismiss anchor is structural, never a translated label;
* whether its one button dismisses it, whether Escape does, and whether it returns on
  the next load (once per profile, or every load).

Credit-free: navigation, DOM reads, and clicks on the dialog's own button only. It never
follows the changelog link. Headless by default.

    python scripts/dev/spike_1933_changelog_dialog.py --profile <name> --project <id>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gflow_cli.api.routes import EDITOR_BOOTSTRAP_URL  # noqa: E402

from _spike_common import (  # noqa: E402, isort: skip
    build_client,
    default_out_path,
    resolve_profile_dir,
    step,
)

DIALOG = "#changelog-dialog"
READY = ".settings-trigger-button"

_DESCRIBE_JS = r"""(sel) => {
  const d = document.querySelector(sel);
  if (!d) return null;
  const r = d.getBoundingClientRect();
  const lig = (e) => [...e.querySelectorAll('mat-icon, .google-symbols, i')]
    .map(x => (x.textContent || '').trim()).filter(t => /^[a-z0-9_]{2,40}$/.test(t));
  const attrs = (e) => Object.fromEntries([...e.attributes]
    .filter(a => !/^_ng/.test(a.name)).map(a => [a.name, a.value.slice(0, 80)]));
  const chain = [];
  for (let e = d; e && e !== document.body; e = e.parentElement)
    chain.push(e.tagName.toLowerCase() + (e.id ? '#' + e.id : '')
      + (e.getAttribute('role') ? `[role=${e.getAttribute('role')}]` : '')
      + (e.className && typeof e.className === 'string'
         ? '.' + e.className.trim().split(/\s+/).slice(0, 3).join('.') : ''));
  return {
    tag: d.tagName.toLowerCase(), attrs: attrs(d), visible: r.width > 0 && r.height > 0,
    rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
    ancestors: chain.slice(0, 8),
    buttons: [...d.querySelectorAll('button')].map(b => ({attrs: attrs(b), lig: lig(b),
      text_len: (b.textContent || '').trim().length})),
    links: [...d.querySelectorAll('a')].map(a => ({href: a.getAttribute('href'),
      target: a.getAttribute('target'), lig: lig(a)})),
    iframes: [...d.querySelectorAll('iframe')].map(f => f.getAttribute('src')),
    close_ligature_buttons: d.querySelectorAll("button mat-icon").length,
    in_role_dialog: !!d.closest("[role='dialog']"),
    role_dialog_has_changelog_link: !!document.querySelector(
      "[role='dialog'] a[href*='changelog']"),
    backdrop: document.querySelectorAll('.cdk-overlay-backdrop').length,
    body_pointer_events: getComputedStyle(document.body).pointerEvents,
  };
}"""


async def _visible(page: Any, sel: str) -> bool:
    try:
        return await page.locator(sel).first.is_visible()
    except Exception:  # noqa: BLE001 - a read during navigation
        return False


async def _watch(page: Any, t0: float, watch_s: float) -> dict[str, Any]:
    """Poll until the dialog shows or ``watch_s`` passes; times are seconds from goto."""
    ready_at = dialog_at = None
    while time.monotonic() - t0 < watch_s:
        now = round(time.monotonic() - t0, 2)
        if ready_at is None and await _visible(page, READY):
            ready_at = now
        if dialog_at is None and await _visible(page, DIALOG):
            dialog_at = now
        if dialog_at is not None and ready_at is not None:
            break
        await page.wait_for_timeout(200)
    return {"ready_at_s": ready_at, "dialog_at_s": dialog_at}


async def _load(page: Any, project: str, watch_s: float) -> dict[str, Any]:
    t0 = time.monotonic()
    await page.goto(
        f"{EDITOR_BOOTSTRAP_URL.split('?')[0]}/project/{project}", wait_until="domcontentloaded"
    )
    return await _watch(page, t0, watch_s)


async def _dismiss(page: Any, how: str) -> dict[str, Any]:
    if how == "button":
        # Never the first button: it opens the changelog list (measured on load 1).
        await page.locator(f"{DIALOG} button[cdkfocusinitial]").first.click(timeout=5000)
    else:
        await page.keyboard.press("Escape")
    await page.wait_for_timeout(1500)
    return {"how": how, "gone": not await _visible(page, DIALOG), "url": page.url[:60]}


async def _main(profile: str, project: str, loads: int, watch_s: float, headed: bool) -> int:
    profile_dir = resolve_profile_dir(profile)
    runs: list[dict[str, Any]] = []
    async with build_client(profile_dir, headless=not headed) as client:
        page = await client._context.new_page()  # noqa: SLF001 - spike reads the live context
        try:
            for i in range(loads):
                run = await _load(page, project, watch_s)
                run["load"] = i + 1
                if run["dialog_at_s"] is not None:
                    run["dom"] = await page.evaluate(_DESCRIBE_JS, DIALOG)
                    shot = default_out_path(f"changelog_dialog_load{i + 1}", ".png")
                    await page.screenshot(path=str(shot))
                    # Alternate: Escape on even loads, the dialog's button on odd ones.
                    first = "escape" if i % 2 else "button"
                    run["dismiss"] = [await _dismiss(page, first)]
                    if not run["dismiss"][0]["gone"]:
                        run["dismiss"].append(
                            await _dismiss(page, "button" if first == "escape" else "escape")
                        )
                step(
                    f"load{i + 1}",
                    json.dumps({k: run.get(k) for k in ("ready_at_s", "dialog_at_s", "dismiss")}),
                )
                runs.append(run)
        finally:
            await page.close()
    out = default_out_path("spike_1933_changelog_dialog")
    payload = {"profile": profile, "project": project[:8] + "...", "runs": runs}
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    step("out", str(out))
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--loads", type=int, default=3)
    ap.add_argument("--watch", type=float, default=30.0)
    ap.add_argument("--headed", action="store_true")
    a = ap.parse_args()
    raise SystemExit(asyncio.run(_main(a.profile, a.project, a.loads, a.watch, a.headed)))
