#!/usr/bin/env python3
"""#1554 spike (0 credits; image quota): do `image upload`, `image upscale --scale 2k` and
`image batch` behave the same in a headless Chrome as in a headed one?

Question
--------
The three commands drive Flow's UI (an upload dialog, the image's download menu, the
stay-mounted batch composer) and launch Chrome headed under ``auto`` today. Does each one work
headless?

Method
------
The real CLI as a subprocess, ``--runs`` times per command and mode (headless first, then the
headed control), with ``GFLOW_CLI_BROWSER_VISIBILITY`` set to the mode:

1. ``image upload <file>``: a new project with the uploaded asset; exit 0 and an asset UUID on
   stdout.
2. ``image upscale <media id> --scale 2k --project <id> --json``: exit 0 and a saved file.
3. ``image batch <manifest>`` with one prompt, count 1: exit 0 and one saved image.

Cost: 0 credits. Each batch run spends one image of daily quota; upload creates one project per
run.

Pre-registered readings (written before the first run)
------------------------------------------------------
| Headless | Headed | Reading |
|---|---|---|
| N/N for a command | N/N | same behaviour: that command can launch headless under ``auto`` |
| fewer than N/N | N/N | headless differs: that command stays headed; record the error |
| any | fewer than N/N | the control failed: unmeasured for that command |

Usage::

    uv run python scripts/dev/spike_headless_image_ui.py --profile <name> --image <file.jpg> \
        --media-id <image id> --project <its project id> --runs 2
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _gflow(args: list[str], mode: str) -> tuple[int, str, str, float]:
    env = {**os.environ, "GFLOW_CLI_BROWSER_VISIBILITY": mode, "PYTHONUTF8": "1"}
    started = time.monotonic()
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, the spike's own CLI
            [sys.executable, "-m", "gflow_cli", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
            timeout=900,  # one stuck browser run must not hang the whole spike
        )
    except subprocess.TimeoutExpired:  # record the timeout and keep comparing
        return -1, "", "timed out after 900 s", round(time.monotonic() - started, 1)
    return proc.returncode, proc.stdout, proc.stderr, round(time.monotonic() - started, 1)


def _files(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file() and p.stat().st_size > 1_000]


def _commands(args: argparse.Namespace, out: Path) -> dict[str, list[str]]:
    manifest = out / "batch.json"
    manifest.write_text(json.dumps([{"text": "a small blue pebble, studio light", "count": 1}]))
    scope = ["--profile", args.profile]
    upscale = ["image", "upscale", args.media_id, "--scale", "2k", "--project", args.project]
    return {
        "upload": ["image", "upload", args.image, *scope],
        "upscale 2k": [*upscale, "--out", str(out / "upscale"), "--json", *scope],
        "batch": ["image", "batch", str(manifest), "--out", str(out / "batch"), *scope],
    }


def _ok(name: str, code: int, stdout: str, out: Path) -> bool:
    if code != 0:
        return False
    if name == "upload":
        return bool(_UUID.search(stdout))
    return bool(_files(out / ("upscale" if name.startswith("upscale") else "batch")))


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--media-id", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--runs", type=int, default=2)
    args = parser.parse_args()
    results: list[dict[str, Any]] = []
    for mode in ("headless", "headed"):
        for _ in range(args.runs):
            with tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                for name, argv in _commands(args, out).items():
                    code, stdout, stderr, secs = _gflow(argv, mode)
                    ok = _ok(name, code, stdout, out)
                    record: dict[str, Any] = {"mode": mode, "cmd": name, "exit": code, "ok": ok}
                    record["seconds"] = secs
                    if not ok:
                        record["tail"] = (stdout + stderr)[-400:]
                    print(json.dumps(record), flush=True)
                    results.append(record)
    for mode in ("headless", "headed"):
        for name in ("upload", "upscale 2k", "batch"):
            ok = sum(r["ok"] for r in results if r["mode"] == mode and r["cmd"] == name)
            print(f"{mode} {name}: {ok}/{args.runs}")


if __name__ == "__main__":
    main()
