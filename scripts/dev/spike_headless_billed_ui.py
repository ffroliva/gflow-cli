#!/usr/bin/env python3
"""#1554 spike ($0): do the billed video UI surfaces reach their submit the same way in a headless
Chrome as in a headed one?

Surfaces: ``edit`` (video-to-video edit of an existing clip, ``jIps6``), ``r2v`` (reference-to-video
from a local image), ``i2v-end`` (image-to-video with local start and end frames) and
``t2v-capped`` (text-to-video under a credit cap, which reads Flow's quote in the UI).

Method: each run opens the profile through the production launcher,
``FlowApiClient(visibility=<mode>)``, drives ONE production migrated-host path straight on the page
(``run_video_edit`` / ``run_video``), lets the page mint its own reCAPTCHA token, and aborts the
billed request before it leaves the browser with the billing guard of
``scripts/dev/spike_1228_route_abort_drift.py`` (its billed set extended with ``jIps6``). It
records which billed RPC the run reached. Headless runs first, then the headed control.

Cost: navigation, uploads and reCAPTCHA mints are free; nothing billed is sent. The caller reads
``gflow credits user`` before and after; the script reads it after every trial and stops on any
drop. Side effect: r2v and i2v-end runs leave uploaded images in the project.

Pre-registered readings (written before the first run)
------------------------------------------------------
| Headless | Headed | Reading |
|---|---|---|
| N/N reach the expected billed RPC | N/N | same up to the submit: one billed headless run decides |
| fewer than N/N | N/N | headless differs before the submit: stays headed |
| any | fewer than N/N | the control failed: unmeasured |
| any LEAK or credit drop | | STOP, report, run nothing else |

Usage::

    uv run python scripts/dev/spike_headless_billed_ui.py --profile <name> \
        --config scripts/dev/_spike_out/spike_1228/ids.json --path edit --runs 2

``ids.json`` holds ``project`` and ``video_media`` (a finished clip in ``project``).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
import spike_1228_route_abort_drift as drift  # noqa: E402

drift.BILLED = drift.BILLED | {"jIps6"}  # the guard reads the module global at call time
EXPECTED = {
    "edit": {"jIps6"},
    "r2v": set(drift.BILLED),
    "i2v-end": {"eb1hJf", "nprQif"},
    "t2v-capped": {"YhhmEf", "MZZa6b", "nprQif"},
}
PROMPT = "a slow dolly across a quiet harbour at dawn"


async def drive(path: str, page: Any, ids: dict[str, str], tmp: Path) -> None:
    from gflow_cli.api.transports import migrated_composer as mc
    from gflow_cli.api.transports.migrated_video_edit import run_video_edit
    from gflow_cli.api.video import Aspect, EditVideoRequest, GenerateVideoRequest, Mode, VideoModel

    async def save(_name: str, _data: bytes) -> Path:
        raise AssertionError("nothing should be downloaded")

    common: dict[str, Any] = {"save": save, "poll_timeout_s": 30.0, "download": False}
    if path == "edit":
        req = EditVideoRequest(prompt=PROMPT, source_media_id=ids["video_media"])
        await run_video_edit(page, req, project_id=ids["project"], on_started=None, **common)
        return
    start = drift.frame_png(tmp / "start.png")
    fields: dict[str, Any] = {"prompt": PROMPT, "aspect": Aspect.PORTRAIT}
    if path == "r2v":
        fields |= {"mode": Mode.R2V, "reference_images": (start,)}
    elif path == "i2v-end":
        end = drift.frame_png(tmp / "end.png")
        fields |= {"mode": Mode.I2V, "start_image": start, "end_image": end}
        fields["model"] = VideoModel.VEO_3_1_LITE
    elif path == "t2v-capped":
        fields |= {"mode": Mode.T2V, "max_credits": 20}
    else:
        raise SystemExit(f"unknown path {path}")
    await mc.run_video(
        page, GenerateVideoRequest(**fields), project_id=ids["project"], on_started=None, **common
    )


async def one_run(path: str, mode: str, profile_dir: Path, ids: dict[str, str]) -> dict[str, Any]:
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.submit_policy import BrowserVisibility

    guard = drift.Guard()
    started = time.monotonic()
    outcome = "captured"
    async with FlowApiClient(profile_dir=profile_dir, visibility=BrowserVisibility(mode)) as client:
        page = client._page  # noqa: SLF001 - the spike drives the live page
        assert page is not None
        await page.context.route("**/batchexecute**", guard.on_route)
        page.context.on("response", guard.on_response)
        tmp = drift.OUT / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        task = asyncio.create_task(drive(path, page, ids, tmp))
        waiter = asyncio.create_task(guard.got.wait())
        done, _ = await asyncio.wait({task, waiter}, timeout=180, return_when="FIRST_COMPLETED")
        if waiter in done:
            await asyncio.sleep(3)  # let a second billed request (if any) show itself
        if task.done() and task.exception() is not None:
            exc = task.exception()
            outcome = f"driver ended: {type(exc).__name__}: {str(exc).splitlines()[0][:200]}"
        for t in (task, waiter):
            t.cancel()
            with contextlib.suppress(BaseException):
                await t
    rpcs = sorted({rpc for c in guard.captured for rpc in c.get("billed_ids", ["?"])})
    if not guard.captured:
        outcome = f"UNMEASURED ({outcome})"
    return {
        "path": path,
        "mode": mode,
        "seconds": round(time.monotonic() - started, 1),
        "outcome": outcome,
        "rpcs": rpcs,
        "expected": bool(set(rpcs) & EXPECTED[path]),
        "unresolved": len(guard.unresolved),
        "leaks": len(guard.leaks),
    }


def balance(profile: str) -> object:
    proc = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "gflow_cli", "credits", "user", "--profile", profile, "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=180,
    )
    try:
        return json.loads(proc.stdout).get("credits")
    except ValueError:
        return None


async def main() -> int:
    from gflow_cli.config import get_settings

    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--profile", required=True)
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--path", choices=sorted(EXPECTED), required=True)
    ap.add_argument("--runs", type=int, default=2)
    args = ap.parse_args()
    ids = json.loads(args.config.read_text(encoding="utf-8"))
    profile_dir = get_settings().profile_subdir(args.profile)
    before = balance(args.profile)
    print(json.dumps({"credits_before": before}), flush=True)
    drift.wrap_continue()
    for mode in ("headless", "headed"):
        for _ in range(args.runs):
            rec = await one_run(args.path, mode, profile_dir, ids)
            print(json.dumps(rec), flush=True)
            if rec["leaks"] or rec["unresolved"]:
                print(json.dumps({"STOP": "leak" if rec["leaks"] else "unclassified request"}))
                return 3
            after = balance(args.profile)  # per trial: a drop stops the next one
            print(json.dumps({"credits_after": after}), flush=True)
            if before is None or after is None:
                print(json.dumps({"STOP": "balance unreadable: credit drop unmeasured"}))
                return 4
            if after != before:
                print(json.dumps({"STOP": "credit drop"}))
                return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
