#!/usr/bin/env python3
"""#1554 spike ($0, 0 generations): does the browser path of `media trash` / `media restore`
behave the same in a headless Chrome as in a headed one?

Question
--------
``gflow media trash`` and ``media restore`` first try the browserless wire
(``flow_wire.direct_trash_media``). When that path is off or unavailable they fall back to
``FlowApiClient.trash_media`` / ``restore_media``, which loads flow.google.com, scrapes the
page's ``at`` / ``fsid`` / ``bl`` tokens, and sends ``pGCYOe`` from the page
(``_media_trash_wire.page_set_archived``). The fallback clicks nothing and mints no
reCAPTCHA token. Today it launches headed under ``auto``. Does it work headless?

Method
------
The production service, unchanged: ``trash_media_service`` then ``restore_media_service`` on
one catalogued image with ``GFLOW_CLI_WIRE_READS=0`` (forces the browser fallback) and
``GFLOW_CLI_BROWSER_VISIBILITY`` set to the mode under test, ``--runs`` times per mode, headless
first, then the headed control. Each reply is parsed by the production parser, which
checks the echoed id and the archived flag. The item ends restored; if a restore fails the
script prints the id so it can be restored by hand.

Cost: 0 credits, 0 quota. ``pGCYOe`` only flips the archived flag.

Pre-registered readings (written before the first run)
------------------------------------------------------
| Headless | Headed | Reading |
|---|---|---|
| N/N trash+restore parsed | N/N | same behaviour: the fallback can launch headless under ``auto`` |
| fewer than N/N | N/N | headless differs: the fallback stays headed; record the error class |
| any | fewer than N/N | the control failed: unmeasured, settles nothing |
| 0/N, ``AuthExpiredError`` (no ``at``) | N/N | headless page not signed in: stays headed |

Usage::

    uv run python scripts/dev/spike_headless_media_trash.py --profile denon82 \
        --media-id <catalogued id> --runs 2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time
from typing import Any

from gflow_cli import config
from gflow_cli.services.media_trash import restore_media_service, trash_media_service


async def _one_run(profile: str, media_id: str, mode: str) -> dict[str, Any]:
    # The production settings path: wire reads off forces the browser fallback, and the
    # explicit visibility reaches FlowApiClient through plan_visibility.
    os.environ["GFLOW_CLI_WIRE_READS"] = "0"
    os.environ["GFLOW_CLI_BROWSER_VISIBILITY"] = mode
    config.reset_settings()
    started = time.monotonic()
    record: dict[str, Any] = {"mode": mode}
    trashed = True  # pessimistic: a reply that fails to parse may still have trashed it
    try:
        trash = await trash_media_service(media_id, profile=profile, route="spike.trash")
        record["trash"] = {"status": trash.status, "archived": trash.archived}
        restore = await restore_media_service(media_id, profile=profile, route="spike.restore")
        trashed = False
        record["restore"] = {"status": restore.status, "archived": restore.archived}
        record["ok"] = trash.archived is True and restore.archived is False
    except Exception as exc:  # the spike records every outcome
        record["ok"] = False
        record["error"] = f"{type(exc).__name__}: {exc}"[:300]
        if trashed:
            record["restore_by_hand"] = f"gflow media restore {media_id} --profile {profile}"
    record["seconds"] = round(time.monotonic() - started, 1)
    return record


async def _main(args: argparse.Namespace) -> None:
    results: list[dict[str, Any]] = []
    for mode in ("headless", "headed"):
        for _ in range(args.runs):
            result = await _one_run(args.profile, args.media_id, mode)
            print(json.dumps(result))
            results.append(result)
    for mode in ("headless", "headed"):
        ok = sum(1 for r in results if r["mode"] == mode and r["ok"])
        print(f"{mode}: {ok}/{args.runs}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--media-id", required=True)
    parser.add_argument("--runs", type=int, default=2)
    asyncio.run(_main(parser.parse_args()))


if __name__ == "__main__":
    main()
