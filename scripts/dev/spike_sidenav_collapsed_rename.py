r"""Does a collapsed left sidenav hide the project title input, and what expands it? ($0, #2145)

One run creates one empty project, then on its project page:

  1. records the title input count and every ligature button in the expanded layout;
  2. sets ``localStorage['flow-sidenav-collapsed'] = 'true'`` and reloads, records the same;
  3. runs ``migrated_composer.rename_project`` as shipped (before #2145: selector drift
     when the input is unmounted; after #2145: opens the rail and renames);
  4. if the expand candidate (``button`` carrying the ``left_panel_open`` ligature) is
     still visible after step 3, clicks it and records the title input and the stored
     flag again; if step 3 already opened the rail, records ``already_open`` instead.

Pre-registered reading:

| Observation                                              | Reading                             |
|----------------------------------------------------------|-------------------------------------|
| collapsed: input count 0, one visible left_panel_open    | #2145 reproduced; toggle is anchor  |
| expanded: left_panel_open count 0                        | the anchor never matches expanded   |
| after click (or already_open): input visible, flag false | the click (or fix) opens the rail   |

Raw captures go to ``scripts/dev/_spike_out/`` (gitignored). The script restores the flag it
found before exiting. Run it on a profile whose rail is expanded: the flag is read after
``create_project``, which can itself open a collapsed rail, so a profile that starts collapsed
is restored to expanded.

    uv run python scripts/dev/spike_sidenav_collapsed_rename.py --profile <name>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _spike_common import default_out_path, resolve_profile_dir, step  # noqa: E402

from gflow_cli.api.client import FlowApiClient  # noqa: E402
from gflow_cli.config import Settings  # noqa: E402

_KEY = "flow-sidenav-collapsed"
_TOGGLE = "button:has(i.google-symbols:text-is('left_panel_open'))"

_DOM_JS = """() => {
  const vis = (el) => !!(el && el.getClientRects().length);
  const inputs = [...document.querySelectorAll('flow-editable-text input')];
  const ligs = [...document.querySelectorAll('button i.google-symbols')]
    .map(i => ({lig: (i.textContent || '').trim(), visible: vis(i.closest('button'))}))
    .filter(x => /panel|menu|side/.test(x.lig));
  return {
    flag: localStorage.getItem('flow-sidenav-collapsed'),
    inputs: inputs.length,
    inputs_visible: inputs.filter(vis).length,
    header_collapsed: document.querySelectorAll('.project-header-row.is-collapsed').length,
    ligatures: ligs,
  };
}"""


async def _snap(page: Any, label: str) -> dict[str, Any]:
    await page.wait_for_timeout(4000)
    dom = await page.evaluate(_DOM_JS)
    dom["toggle_count"] = await page.locator(_TOGGLE).count()
    dom["toggle_visible"] = bool(await page.locator(f"{_TOGGLE}:visible").count())
    step(label, json.dumps(dom))
    return dom


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    args = ap.parse_args()
    profile_dir = resolve_profile_dir(args.profile)
    settings = Settings(flow_host="flow.google.com", incident_capture=False)
    out = default_out_path("sidenav_collapsed_rename")
    result: dict[str, Any] = {}
    tag = uuid.uuid4().hex[:6]
    from gflow_cli.api.transports import migrated_composer  # noqa: PLC0415

    async with FlowApiClient(profile_dir=profile_dir, settings=settings) as client:
        info = await client.create_project(title=f"spike-2145-{tag}")
        result["project_id"] = info.project_id
        page = client._page  # noqa: SLF001
        assert page is not None
        original = await page.evaluate(f"localStorage.getItem('{_KEY}')")
        result["original_flag"] = original
        try:
            result["expanded"] = await _snap(page, "expanded")
            await page.evaluate(f"localStorage.setItem('{_KEY}', 'true')")
            await page.reload(wait_until="domcontentloaded")
            result["collapsed"] = await _snap(page, "collapsed")
            try:
                saved = await migrated_composer.rename_project(
                    page, info.project_id, f"spike-2145-{tag}-r", timeout_s=40
                )
                result["rename"] = {"ok": True, "saved": saved}
            except Exception as exc:  # noqa: BLE001 - a spike records, never fails
                result["rename"] = {"ok": False, "error": type(exc).__name__, "detail": str(exc)}
            step("rename as shipped", json.dumps(result["rename"]))
            if result["collapsed"]["toggle_count"]:
                visible_toggle = page.locator(f"{_TOGGLE}:visible")
                if await visible_toggle.count():
                    try:
                        await visible_toggle.first.click(timeout=10_000)
                        result["after_click"] = await _snap(page, "after click")
                    except Exception as exc:  # noqa: BLE001 - a spike records, never fails
                        result["after_click"] = {
                            "ok": False,
                            "error": type(exc).__name__,
                            "detail": str(exc),
                        }
                        step("after click failed", json.dumps(result["after_click"]))
                else:
                    after_rename = await _snap(page, "after rename (already open)")
                    result["after_click"] = {"already_open": True, **after_rename}
        finally:
            if original is None:
                await page.evaluate(f"localStorage.removeItem('{_KEY}')")
            else:
                await page.evaluate(f"localStorage.setItem('{_KEY}', '{original}')")
    out.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    step("done", str(out))


if __name__ == "__main__":
    asyncio.run(main())
