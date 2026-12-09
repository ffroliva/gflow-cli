#!/usr/bin/env python3
"""#1605 spike ($0): what does the clip editor show when ``gflow video edit MEDIA_ID`` times out?

Opens ``/project/<pid>/edit/<media id>`` through the production launcher, with every billed
``batchexecute`` request aborted before it leaves the browser (the guard of
``spike_1228_route_abort_drift.py``, its billed set extended with ``jIps6``), and records:

- every button inside ``flow-edit-video-prompt-box``: icon ligatures, text, ``disabled`` and
  ``aria-disabled``, and the element that receives a click at its centre;
- whether the production model trigger (``CLIP_EDITOR_MODEL_TRIGGER``) accepts a trial click;
- the menu items the trigger opens, when it does, each with its disabled state;
- any link beside the box (an upgrade link is the plan-gate signal measured for Extend, #1334);
- a screenshot and the prompt box's outer HTML, under ``_spike_out/spike_1605/``.

Nothing is typed and nothing is submitted; a menu opened by the probe is closed with Escape.

Pre-registered readings
-----------------------
| Observation | Reading |
|---|---|
| trigger absent, another control in its place | selector drift: re-anchor |
| trigger present, ``disabled``/``aria-disabled`` | Flow withholds the control: plan or clip gate |
| trigger present, enabled, click intercepted | an overlay covers it: dismiss it first |
| trigger present, enabled, menu items disabled | Flow withholds edit models: plan or clip gate |

Usage::

    uv run python scripts/dev/spike_1605_clip_editor_dom.py --profile <name> \
        --project <pid> --media <media id> [--headed] [--drive]

``--drive`` runs the production ``run_video_edit`` instead of the DOM probe and exits 4 unless
the guard captured (and aborted) a ``jIps6``. ``billed_aborted`` lists the aborted RPC ids.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
import spike_1228_route_abort_drift as drift  # noqa: E402

drift.BILLED = drift.BILLED | {"jIps6"}
OUT = Path(__file__).parent / "_spike_out" / "spike_1605"

_BUTTONS_JS = r"""(box) => {
  const root = document.querySelector(box);
  if (!root) return null;
  return [...root.querySelectorAll('button')].map((b) => {
    const r = b.getBoundingClientRect();
    const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return {
      icons: [...b.querySelectorAll('mat-icon, i')].map((i) => i.textContent.trim()),
      text: b.textContent.trim().slice(0, 80),
      cls: b.className.slice(0, 80),
      disabled: b.disabled, aria_disabled: b.getAttribute('aria-disabled'),
      rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
      hit_is_self: !!hit && (hit === b || b.contains(hit)),
      hit: hit ? `${hit.tagName.toLowerCase()}.${String(hit.className).slice(0, 60)}` : null,
    };
  });
}"""

_LINKS_JS = r"""() => [...document.querySelectorAll('a[href]')]
  .map((a) => ({href: a.href.slice(0, 120), text: a.textContent.trim().slice(0, 60)}))
  .filter((a) => !a.href.includes('/project/'))"""


async def probe(page: Any, project: str, media: str) -> dict[str, Any]:
    from gflow_cli.api.transports.migrated_video_edit import (
        CLIP_EDITOR_BOX,
        CLIP_EDITOR_MODEL_TRIGGER,
    )

    rec: dict[str, Any] = {}
    await page.goto(
        f"https://flow.google.com/project/{project}/edit/{media}", wait_until="domcontentloaded"
    )
    try:
        await page.locator(CLIP_EDITOR_BOX).first.wait_for(state="visible", timeout=30_000)
        rec["box"] = "visible"
    except Exception as exc:  # noqa: BLE001 - a spike records, it does not decide
        rec["box"] = f"absent: {type(exc).__name__}"
    await page.wait_for_timeout(4000)  # let late overlays (promos, tours) show themselves
    rec["url"] = page.url
    rec["buttons"] = await page.evaluate(_BUTTONS_JS, CLIP_EDITOR_BOX)
    rec["links"] = await page.evaluate(_LINKS_JS)
    rec["dialogs"] = await page.locator("[role='dialog'], .cdk-overlay-pane").count()
    OUT.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(OUT / "editor.png"))
    html = await page.evaluate(
        "(s) => document.querySelector(s)?.outerHTML ?? null", CLIP_EDITOR_BOX
    )
    (OUT / "editor_box.html").write_text(html or "", encoding="utf-8")
    trigger = page.locator(CLIP_EDITOR_MODEL_TRIGGER)
    rec["trigger_count"] = await trigger.count()
    if rec["trigger_count"]:
        first = trigger.first
        rec["trigger_text"] = (await first.text_content() or "").strip()
        try:
            await first.click(trial=True, timeout=4000)
            rec["trial_click"] = "ok"
        except Exception as exc:  # noqa: BLE001
            rec["trial_click"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:300]}"
            log_lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
            rec["trial_click_log"] = log_lines[-8:]
        if rec["trial_click"] == "ok":
            try:
                await first.click(timeout=4000)
                items = page.locator(
                    ".cdk-overlay-container [role='menuitem'], "
                    ".cdk-overlay-container [role='menuitemradio']"
                )
                await page.wait_for_timeout(1500)
                rec["menu_items"] = await items.evaluate_all(
                    "(els) => els.map((e) => ({text: e.textContent.trim().slice(0, 80), "
                    "disabled: e.disabled ?? null, aria: e.getAttribute('aria-disabled')}))"
                )
                await page.screenshot(path=str(OUT / "menu.png"))
                await page.keyboard.press("Escape")
            except Exception as exc:  # noqa: BLE001 - keep the record printable
                rec["menu"] = f"{type(exc).__name__}: {str(exc).splitlines()[0][:300]}"
    return rec


async def drive(page: Any, project: str, media: str) -> dict[str, Any]:
    """Run the production ``run_video_edit`` (billed submit aborted) and record its error chain."""
    from gflow_cli.api.transports.migrated_video_edit import run_video_edit
    from gflow_cli.api.video import EditVideoRequest

    async def save(_name: str, _data: bytes) -> Path:
        raise AssertionError("nothing should be downloaded")

    req = EditVideoRequest(prompt="make it a snowy evening", source_media_id=media)
    chain: list[str] = []
    try:
        await asyncio.wait_for(
            run_video_edit(
                page,
                req,
                project_id=project,
                save=save,
                poll_timeout_s=30.0,
                download=False,
                on_started=None,
            ),
            timeout=180,
        )
    except Exception as exc:  # noqa: BLE001 - a spike records every outcome
        node: BaseException | None = exc
        while node is not None:
            chain.append(f"{type(node).__name__}: {str(node)[:900]}")
            node = node.__cause__ or node.__context__
    OUT.mkdir(parents=True, exist_ok=True)
    await page.screenshot(path=str(OUT / "drive_end.png"))
    return {"drive_chain": chain}


async def main() -> int:
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.submit_policy import BrowserVisibility
    from gflow_cli.config import get_settings

    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--profile", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--media", required=True)
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--drive", action="store_true", help="run the production driver instead")
    args = ap.parse_args()
    drift.wrap_continue()
    guard = drift.Guard()
    mode = BrowserVisibility("headed" if args.headed else "headless")
    profile_dir = get_settings().profile_subdir(args.profile)
    async with FlowApiClient(profile_dir=profile_dir, visibility=mode) as client:
        page = client._page  # noqa: SLF001 - the spike drives the live page
        assert page is not None
        await page.context.route("**/batchexecute**", guard.on_route)
        page.context.on("response", guard.on_response)
        run = drive if args.drive else probe
        rec = await run(page, args.project, args.media)
    rpcs = sorted({rpc for c in guard.captured for rpc in c.get("billed_ids", ["?"])})
    rec |= {"billed_aborted": rpcs, "leaks": len(guard.leaks)}
    print(json.dumps(rec, indent=1))
    if guard.leaks:
        return 3
    # --drive must reach the submit: nothing billed captured means the driver stopped earlier.
    return 4 if args.drive and "jIps6" not in rpcs else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
