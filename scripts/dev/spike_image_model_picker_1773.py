"""#1773: what does the flow.google.com image model picker render after its click?

The report: ``image i2i --model nano2.1`` with two local ``--ref`` files waits 5 s for
``[role='menuitem']`` after clicking the settings pane's ``arrow_drop_down`` button in
``SettingsPaneMixin._select_image_model`` and times out (Flow build 20261203.00_p0).

This drives the production path (``FlowApiClient.generate_image``) and replaces
``_select_image_model`` with a probe that records, around the same click:

* every ``arrow_drop_down`` button in the settings pane (visible, text, outerHTML head),
  so a picker that moved or gained a sibling is visible;
* after the click, the counts of ``menuitem`` / ``menuitemradio`` / ``option`` /
  ``menu`` / ``listbox`` roles anywhere in the document, the overlay container's tail,
  and ``elementFromPoint`` over the button (occlusion).

The probe then raises, so nothing is ever submitted. Cost: $0, no quota.

Pre-registered readings:

| Outcome | Reading |
|---|---|
| menuitem count > 0 after the click | does not reproduce here; settles nothing |
| a menu renders with another role | the item role changed: the selector is stale |
| nothing opens, the button is occluded | something covers the picker |
| nothing opens, another button is first | the picker anchor matches the wrong control |

Usage::

    uv run python scripts/dev/spike_image_model_picker_1773.py --profile ffroliva \\
        --project <id> --ref a.jpg --ref b.jpg
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _spike_common import build_client, default_out_path, resolve_profile_dir  # noqa: E402

from gflow_cli.api.image import GenerateImageRequest, Model  # noqa: E402
from gflow_cli.api.transports import _mc_settings_pane  # noqa: E402
from gflow_cli.api.transports._mc_common import _ligature  # noqa: E402

_READ = """
(btn) => {
  const roles = ['menuitem','menuitemradio','menuitemcheckbox','option','menu','listbox'];
  const counts = {};
  for (const r of roles) {
    const all = Array.from(document.querySelectorAll(`[role='${r}']`));
    counts[r] = { total: all.length, visible: all.filter(e => e.offsetParent !== null).length,
                  texts: all.slice(0, 8).map(e => (e.innerText||'').replace(/\\s+/g,' ').trim()) };
  }
  let occluder = null;
  if (btn) {
    const r = btn.getBoundingClientRect();
    const el = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    occluder = el ? { tag: el.tagName, inside: btn.contains(el),
                      html: el.outerHTML.slice(0, 300) } : null;
  }
  const ov = document.querySelector('.cdk-overlay-container');
  return { counts, occluder, overlay_tail: ov ? ov.innerHTML.slice(-6000) : null,
           expanded: btn ? btn.getAttribute('aria-expanded') : null,
           haspopup: btn ? btn.getAttribute('aria-haspopup') : null };
}
"""

_RESULT: dict[str, Any] = {}


class _ProbeDoneError(Exception):
    pass


async def _probe(self: Any, page: Any, pane: Any, model: Any) -> None:
    buttons = pane.locator("button").filter(has=_ligature(page, "arrow_drop_down"))
    listing = []
    for i in range(await buttons.count()):
        b = buttons.nth(i)
        listing.append(
            {
                "visible": await b.is_visible(),
                "text": (await b.text_content() or "").strip(),
                "html": (await b.evaluate("e => e.outerHTML"))[:400],
            }
        )
    _RESULT["pane_dropdown_buttons"] = listing
    _RESULT["pane_html_head"] = (await pane.evaluate("e => e.outerHTML"))[:8000]
    button = buttons.first
    _RESULT["before"] = await button.evaluate(_READ)
    await button.click(timeout=4000)
    for ms in (500, 2000, 5000):
        await asyncio.sleep(ms / 1000)
        _RESULT[f"after_{ms}ms"] = await button.evaluate(_READ)
    raise _ProbeDoneError


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--ref", action="append", required=True)
    args = ap.parse_args()
    _mc_settings_pane.SettingsPaneMixin._select_image_model = _probe  # type: ignore[method-assign]
    req = GenerateImageRequest(
        prompt="spike: combine both references",
        model=Model.NARWHAL,
        ref_paths=tuple(Path(r) for r in args.ref),
    )
    async with build_client(resolve_profile_dir(args.profile)) as client:
        try:
            await client.generate_image(project_id=args.project, req=req)
        except BaseException as e:  # noqa: BLE001 - the probe aborts by raising
            _RESULT["terminated_by"] = f"{type(e).__name__}: {str(e)[:300]}"
    out = default_out_path("spike_image_model_picker_1773")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(_RESULT, indent=2), encoding="utf-8")
    print(out)


if __name__ == "__main__":
    asyncio.run(main())
