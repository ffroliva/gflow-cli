#!/usr/bin/env python3
"""#1554 spike (0 credits measured for 720p / 270p; 4K bills on Ultra): do the video download-menu
upscales behave the same in a headless Chrome as in a headed one?

Method: the real CLI, ``gflow video upscale <media id> --scale <s> --project <id> --json`` with
``--browser-visibility`` set to the mode, ``--runs`` times per scale, headless first, then the
headed control. A run passes on exit 0 with a saved file. The credit balance is read before and
after.

Pre-registered readings (written before the first run)
------------------------------------------------------
| Headless | Headed | Reading |
|---|---|---|
| N/N for a scale | N/N | same behaviour: that scale can launch headless under ``auto`` |
| fewer than N/N | N/N | headless differs: that scale stays headed |
| any | fewer than N/N (for example exit 22, scale not offered) | unmeasured for that scale |

Usage::

    uv run python scripts/dev/spike_headless_video_upscale.py --profile <name> \
        --media-id <clip id> --project <its project> --scales 720p 270p --runs 2
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def _gflow(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv, the spike's own CLI
        [sys.executable, "-m", "gflow_cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},
        check=False,
        timeout=900,
    )


def _balance(profile: str) -> object:
    proc = _gflow(["credits", "user", "--profile", profile, "--json"])
    try:
        return json.loads(proc.stdout).get("credits")
    except ValueError:
        return None


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--media-id", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument(
        "--scales", nargs="+", default=["720p", "270p"], help="add 4k explicitly: it bills on Ultra"
    )
    parser.add_argument("--runs", type=int, default=2)
    args = parser.parse_args()
    print(json.dumps({"credits_before": _balance(args.profile)}))
    for mode in ("headless", "headed"):
        for scale in args.scales:
            for _ in range(args.runs):
                with tempfile.TemporaryDirectory() as out:
                    proc = _gflow(
                        ["video", "upscale", args.media_id, "--scale", scale]
                        + ["--project", args.project, "--profile", args.profile]
                        + ["--browser-visibility", mode, "--out", out, "--json"]
                    )
                    saved = [p for p in Path(out).rglob("*") if p.is_file()]
                    record = {"mode": mode, "scale": scale, "exit": proc.returncode}
                    record["ok"] = proc.returncode == 0 and bool(saved)
                    print(json.dumps(record), flush=True)
    print(json.dumps({"credits_after": _balance(args.profile)}))


if __name__ == "__main__":
    main()
