r"""Which tab does flow.google.com's home open on, and does Flow remember the choice? ($0)

Context: the home page was redesigned. Its root is ``flow-home-page`` with two
``button[role=tab]`` pills (``spark`` = quick flows, ``grid_view`` = projects). The projects
grid (``flow-projects-grid``, which holds the New project button) is rendered only while the
``grid_view`` tab is the selected one; the legacy ``flow-projects-page`` is gone. A canary
profile that opens on the ``spark`` tab therefore never shows the button (#2085 reporters
measured the same and found the choice is remembered between visits).

This probe answers what a fix must know, with structure only (never display text):

  1. which tab is selected on a fresh page, and what marks "selected" (aria-selected, class)
  2. which requests a tab click sends (is the choice stored on Flow's server?)
  3. whether a NEW page, in the same profile, opens on the tab last clicked (persistence)

It clicks tab pills only. It creates nothing and spends nothing. It ENDS by restoring the tab
named by ``--restore`` (default ``spark``): a spike that leaves the profile on the grid would
hide the very drift it studies from the next canary run.

Pre-registered reading (outcome -> reading):

- fresh page on spark shows no grid and no button, and the grid and button appear after the
  click -> the create path must select the projects tab first
- a new page after the click opens on the grid -> Flow remembers it: the tab is state
- a click sends a batchexecute call -> the choice is stored server-side (note the rpcid)
- a click sends none, yet a new page opens on the grid -> stored in the browser profile
- a new page after the click opens on spark again -> not remembered
- aria-selected absent on both tabs -> "selected" must be read from the class or the grid
- the profile lands on /about or sign-in -> unmeasured for that profile; settles nothing

    python scripts/dev/spike_home_tab_state.py --profile ffroliva
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _spike_common import (  # noqa: E402, isort: skip
    build_client,
    default_out_path,
    resolve_profile_dir,
    step,
)

ROOT = "https://flow.google.com/"
TAB = "flow-home-page button[role='tab']"
LIGATURE = {"spark": "spark", "projects": "grid_view"}

_SNAPSHOT_JS = """
() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const tabs = [...document.querySelectorAll("flow-home-page button[role='tab']")].map((t) => ({
    ligature: (t.querySelector('mat-icon')?.textContent || '').trim(),
    aria_selected: t.getAttribute('aria-selected'),
    tabindex: t.getAttribute('tabindex'),
    classes: String(t.className).slice(0, 160),
    visible: vis(t),
  }));
  const has = (sel) => document.querySelectorAll(sel).length;
  return {
    url: location.href,
    tabs,
    flow_home_page: has('flow-home-page'),
    flow_projects_page: has('flow-projects-page'),
    flow_projects_grid: has('flow-projects-grid'),
    project_links: has('a[href*="/project/"]'),
    new_project_button: has("flow-projects-grid button:has(mat-icon)") ? [...document
      .querySelectorAll("flow-projects-grid button:has(mat-icon)")]
      .map((b) => (b.querySelector('mat-icon')?.textContent || '').trim()).slice(0, 3) : [],
    // key NAMES only: values can hold account data.
    local_storage_keys: Object.keys(localStorage).slice(0, 60),
  };
}
"""


async def _snapshot(page: Any, label: str, out: dict[str, Any]) -> dict[str, Any]:
    await page.wait_for_selector(TAB, state="visible", timeout=45_000)
    await page.wait_for_timeout(2_000)
    snap = await page.evaluate(_SNAPSHOT_JS)
    out["snapshots"][label] = snap
    selected = [t["ligature"] for t in snap["tabs"] if t["aria_selected"] == "true"]
    step(
        label,
        f"url={snap['url']} selected_by_aria={selected} grid={snap['flow_projects_grid']} "
        f"page={snap['flow_projects_page']} links={snap['project_links']} "
        f"tabs={[(t['ligature'], t['aria_selected'], t['classes'][:50]) for t in snap['tabs']]}",
    )
    return snap


async def main() -> None:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--profile", required=True)
    ap.add_argument("--restore", choices=sorted(LIGATURE), default="spark")
    args = ap.parse_args()
    out: dict[str, Any] = {"profile": args.profile, "snapshots": {}, "click_requests": {}}
    async with build_client(resolve_profile_dir(args.profile)) as client:
        ctx = client._context  # noqa: SLF001 - spike reads the live context

        async def fresh() -> Any:
            page = await ctx.new_page()
            await page.goto(ROOT, wait_until="domcontentloaded", timeout=60_000)
            return page

        async def click(page: Any, which: str, label: str) -> None:
            calls: list[dict[str, Any]] = []

            async def on_response(resp: Any) -> None:
                parts = urlsplit(resp.request.url)
                if "batchexecute" in parts.path:
                    calls.append(
                        {
                            "rpcids": parse_qs(parts.query).get("rpcids"),
                            "status": resp.status,
                            "f_req": (parse_qs(resp.request.post_data or "").get("f.req") or [""])[
                                0
                            ][:300],
                        }
                    )

            page.on("response", lambda r: asyncio.ensure_future(on_response(r)))
            await page.locator(f"{TAB}:has(mat-icon:text-is('{LIGATURE[which]}'))").first.click(
                timeout=15_000
            )
            await page.wait_for_timeout(4_000)
            out["click_requests"][label] = calls
            step(label, f"batchexecute calls after the click: {[c['rpcids'] for c in calls]}")

        try:
            page = await fresh()
            await _snapshot(page, "1_fresh_page", out)
            await click(page, "projects", "2_click_projects")
            await _snapshot(page, "3_after_click_same_page", out)
            await page.close()

            page = await fresh()
            await _snapshot(page, "4_new_page_after_click", out)
            await click(page, args.restore, "5_click_restore")
            await page.close()
        except BaseException:
            # A failed run must not leave the profile on the tab that hides the drift.
            page = await fresh()
            await click(page, args.restore, "5_click_restore_after_failure")
            raise

        page = await fresh()
        await _snapshot(page, "6_new_page_after_restore", out)
        await page.close()
    path = default_out_path(f"spike_home_tab_state_{args.profile}")
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    step("done", f"wrote {path}")


if __name__ == "__main__":
    asyncio.run(main())
