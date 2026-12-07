r"""Does the o8DA4 rename request leave the page when a rename times out? ($0, #1867)

Each run creates one empty project (``FlowApiClient.create_project``), then renames it from a
fresh browser, as ``gflow project rename`` does, while recording:

  * every ``batchexecute`` request (all rpc ids, URL and ``f.req``), its status, and whether
    its body was readable, or the request failed;
  * the project title input's value over time (an init script polls it every 50 ms and
    notes each ``keydown`` Enter with the value at that moment);
  * the rename outcome (title, or error class and detail).

Pre-registered reading:

| On a failing run                                   | Reading                                  |
|----------------------------------------------------|------------------------------------------|
| no request carries o8DA4                           | the page never sent the rename           |
| o8DA4 sent, reply readable, frame present          | gflow's listener missed it (a race)      |
| o8DA4 sent, reply readable, no o8DA4 frame         | Flow answered elsewhere / another shape  |
| o8DA4 sent, request failed or no response          | the network lost it                      |

Raw captures go to ``scripts/dev/_spike_out/`` (gitignored).

    uv run python scripts/dev/spike_rename_o8da4.py --profile <name> --runs 8
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _spike_common import default_out_path, resolve_profile_dir, step  # noqa: E402

from gflow_cli.api.client import FlowApiClient  # noqa: E402
from gflow_cli.api.transports._mc_common import (  # noqa: E402
    batch_rpcids,
    parse_frames,
    request_body,
    url_rpcids,
)
from gflow_cli.config import Settings  # noqa: E402

_WATCH_JS = """
(() => {
  const t0 = performance.now();
  window.__titleLog = [];
  let last = null;
  const note = (kind, v) =>
    window.__titleLog.push({t: Math.round(performance.now() - t0), kind, v});
  setInterval(() => {
    const el = document.querySelector('flow-editable-text input');
    const v = el ? el.value : null;
    if (v !== last) { last = v; note('value', v); }
  }, 50);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      const el = document.querySelector('flow-editable-text input');
      note('enter', el ? el.value : null);
    }
  }, true);
  document.addEventListener('focusout', (e) => {
    const el = e.target;
    if (el && el.matches && el.matches('flow-editable-text input')) note('blur', el.value);
  }, true);
})();
"""


def _ids(request: Any) -> list[str]:
    try:
        return list(batch_rpcids(url_rpcids(str(request.url)), request_body(request)))
    except Exception:  # noqa: BLE001 - a spike records, never fails
        return []


async def _renamed(profile_dir: Path, project_id: str, title: str, timeout_s: float) -> dict:
    events: list[dict[str, Any]] = []
    t0 = time.monotonic()

    def at() -> float:
        return round(time.monotonic() - t0, 3)

    settings = Settings(flow_host="flow.google.com", incident_capture=False)
    async with FlowApiClient(profile_dir=profile_dir, settings=settings) as client:
        assert client._context is not None  # noqa: SLF001
        ctx = client._context  # noqa: SLF001
        await ctx.add_init_script(_WATCH_JS)

        def on_request(req: Any) -> None:
            if "batchexecute" in req.url:
                events.append({"t": at(), "ev": "request", "rpcids": _ids(req)})

        async def on_response(resp: Any) -> None:
            if "batchexecute" not in resp.url:
                return
            entry: dict[str, Any] = {
                "t": at(),
                "ev": "response",
                "status": resp.status,
                "rpcids": _ids(resp.request),
            }
            try:
                text = await resp.text()
                entry["frames"] = [rid for rid, _ in parse_frames(text)]
                if "o8DA4" in text:
                    entry["o8DA4_body"] = text[:600]
            except Exception as exc:  # noqa: BLE001
                entry["unreadable"] = type(exc).__name__
            events.append(entry)

        def on_failed(req: Any) -> None:
            if "batchexecute" in req.url:
                events.append({"t": at(), "ev": "failed", "rpcids": _ids(req), "why": req.failure})

        ctx.on("request", on_request)
        ctx.on("response", on_response)
        ctx.on("requestfailed", on_failed)
        from gflow_cli.api.transports import migrated_composer  # noqa: PLC0415

        page = client._page  # noqa: SLF001
        assert page is not None
        outcome: dict[str, Any]
        try:
            saved = await migrated_composer.rename_project(
                page, project_id, title, timeout_s=timeout_s
            )
            outcome = {"ok": True, "saved": saved == title}
        except Exception as exc:  # noqa: BLE001
            outcome = {"ok": False, "error": type(exc).__name__, "detail": str(exc)[:300]}
        outcome["t_end"] = at()
        try:
            outcome["title_log"] = await page.evaluate("window.__titleLog || []")
        except Exception as exc:  # noqa: BLE001
            outcome["title_log"] = f"unavailable: {type(exc).__name__}"
        await asyncio.sleep(3)  # late replies
    outcome["events"] = events
    outcome["o8DA4_sent"] = any(e["ev"] == "request" and "o8DA4" in e["rpcids"] for e in events)
    return outcome


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--runs", type=int, default=6)
    ap.add_argument("--timeout", type=float, default=40.0)
    args = ap.parse_args()
    profile_dir = resolve_profile_dir(args.profile)
    settings = Settings(flow_host="flow.google.com", incident_capture=False)
    out = default_out_path("rename_o8da4")
    results = []
    for i in range(args.runs):
        tag = uuid.uuid4().hex[:6]
        async with FlowApiClient(profile_dir=profile_dir, settings=settings) as client:
            info = await client.create_project(title=f"spike-1867-{tag}")
        step(f"run {i}", f"created {info.project_id} title_ok={info.title.endswith(tag)}")
        res = await _renamed(profile_dir, info.project_id, f"spike-1867-{tag}-r", args.timeout)
        res["project_id"] = info.project_id
        step(
            f"run {i}",
            f"ok={res['ok']} o8DA4_sent={res['o8DA4_sent']} {res.get('error', '')}",
        )
        results.append(res)
        out.write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    step("done", str(out))


if __name__ == "__main__":
    asyncio.run(main())
