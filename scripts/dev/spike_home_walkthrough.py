r"""What is flow.google.com's home walkthrough, and how is it dismissed? ($0, creates nothing)

Context: from 2026-12-16 every project create on one account failed with exit 23. The home
page opens a three-step tour (`flow-home-walkthrough-card`) in the CDK overlay, and its
`.walkthrough-click-shield` intercepts the click on the Projects tab, so the New project
button never renders.

Mode 1 (default, read-only): land on ``flow.google.com/``, wait for the tour, and record
its controls (tag, classes, text, ARIA), the progress label, which home tab is selected,
and the bounding boxes of the shield and the tabs. Nothing is clicked.

Mode 2 (``--dismiss "<css>"``): click that control while the tour is up, up to four times,
recording the tour's state after each click; then click the Projects tab and record
whether the New project button renders; then reload and record whether the tour returns.
The New project button is never clicked.

Pre-registered reading:

| Outcome                                             | Reading                                 |
|-----------------------------------------------------|-----------------------------------------|
| one click removes the card                          | that control dismisses the tour         |
| the progress label advances (2 / 3)                 | that control steps the tour             |
| the tour returns after reload                       | it is shown on every load until ended   |
| the Projects tab click renders the New project btn  | the tour was the only obstruction       |

Raw captures go to ``scripts/dev/_spike_out/`` (gitignored).

    python scripts/dev/spike_home_walkthrough.py --profile <name>
    python scripts/dev/spike_home_walkthrough.py --profile <name> --dismiss "<css>"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _spike_common import (  # noqa: E402, isort: skip
    build_client,
    default_out_path,
    resolve_profile_dir,
    step,
)

HOME = "https://flow.google.com/"
CARD = "flow-home-walkthrough-card"
PROJECTS_TAB = "flow-home-page button[role='tab']:has(mat-icon:text-is('grid_view'))"
NEW_PROJECT = "flow-projects-grid button:has(mat-icon:text-is('add'))"

_STATE_JS = """
() => {
  const box = (e) => {
    if (!e) return null;
    const r = e.getBoundingClientRect();
    return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)];
  };
  const card = document.querySelector('flow-home-walkthrough-card');
  const tabs = [...document.querySelectorAll("flow-home-page button[role='tab']")].map((t) => ({
    icon: (t.querySelector('mat-icon')?.textContent || '').trim(),
    selected: t.getAttribute('aria-selected'),
    box: box(t),
  }));
  const controls = card ? [...card.querySelectorAll('button, a, [role="button"]')].map((b) => ({
    tag: b.tagName.toLowerCase(),
    classes: b.className,
    text: (b.textContent || '').trim(),
    aria_label: b.getAttribute('aria-label'),
    attrs: [...b.attributes].map((a) => a.name).filter((n) => !n.startsWith('_ng')),
    box: box(b),
  })) : [];
  return {
    url: location.href,
    walkthrough_hosts: document.querySelectorAll('flow-home-walkthrough').length,
    card: !!card,
    progress: (card?.querySelector('.walkthrough-progress')?.textContent || '').trim(),
    card_box: box(card),
    shield_box: box(document.querySelector('.walkthrough-click-shield')),
    card_html_head: card ? card.outerHTML.replace(/_ngcontent-[^=]+=""/g, '').slice(0, 3000) : null,
    controls,
    tabs,
    new_project_buttons: document.querySelectorAll(
      "flow-projects-grid button:has(mat-icon)").length,
  };
}
"""


async def _state(page: Any, tag: str, out: dict[str, Any]) -> dict[str, Any]:
    state: dict[str, Any] = await page.evaluate(_STATE_JS)
    out.setdefault("states", []).append({"tag": tag, **state})
    step(
        tag,
        f"card={state['card']} progress={state['progress']!r} "
        f"tabs={[(t['icon'], t['selected']) for t in state['tabs']]} "
        f"controls={[(c['text'], c['classes'][-40:]) for c in state['controls']]}",
    )
    return state


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--dismiss", default=None, help="CSS of the control to click (mode 2)")
    ap.add_argument("--settle", type=float, default=8.0)
    args = ap.parse_args()

    out: dict[str, Any] = {"profile": args.profile, "dismiss": args.dismiss}
    async with build_client(resolve_profile_dir(args.profile)) as client:
        page = await client._context.new_page()  # noqa: SLF001 - spike reads the live context
        await page.goto(HOME, wait_until="domcontentloaded", timeout=60_000)
        await page.wait_for_timeout(int(args.settle * 1000))
        await _state(page, "landed", out)

        if args.dismiss:
            for i in range(4):
                if not await page.locator(CARD).count():
                    break
                await page.locator(args.dismiss).first.click(timeout=10_000)
                await page.wait_for_timeout(1500)
                await _state(page, f"after_click_{i + 1}", out)
            try:
                await page.locator(PROJECTS_TAB).first.click(timeout=10_000)
                await page.locator(NEW_PROJECT).first.wait_for(state="visible", timeout=15_000)
                step("tab", "New project button visible after the Projects tab click")
                out["new_project_visible"] = True
            except Exception as exc:  # noqa: BLE001 - the spike records, never retries
                step("tab", f"failed: {type(exc).__name__}: {str(exc)[:300]}")
                out["new_project_visible"] = False
            await _state(page, "after_tab", out)
            await page.reload(wait_until="domcontentloaded", timeout=60_000)
            await page.wait_for_timeout(int(args.settle * 1000))
            await _state(page, "after_reload", out)

    path = default_out_path(f"spike_home_walkthrough_{args.profile}")
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    step("done", f"wrote {path}")


if __name__ == "__main__":
    asyncio.run(main())
