r"""#1574: do the 720p export and the 270p GIF export change the credit balance?

Reads the Veo balance (``gflow credits user --json``), exports one catalogued clip through
``gflow video upscale ... --json``, and reads the balance again at once and 30 s later.
Each arm tries the newest clips of its model until Flow offers the scale (exit 22 is passed
over). It may spend credits if a scale bills; the expected cost is 0.

Arms (each prints one JSON line):
  A  720p upscale  an Omni 1.2 Flash clip (360p original, so 720p is Flow's upscale)
  B  720p download a Veo 3.1 Lite clip (720p original)
  C  270p GIF      a Veo 3.1 Lite clip

PRE-REGISTERED READING:
  * balance unchanged on both reads after an arm -> that export measured 0 credits (one
    observation); a later change may treat the scale as free
  * balance lower by N -> that export costs N credits; its refusal stays charged "maybe"
  * an arm with no clip offering the scale -> recorded as not measured

    GFLOW_CLI_PROFILE=<profile> uv run python scripts/dev/spike_1574_export_billing.py [ARM...]
        [--skip N] [--drift]

``ARM`` limits the run to those arms; ``--skip N`` starts at the Nth newest clip (to reach a
clip not exported before); ``--drift`` first reads the balance twice 60 s apart with no
export, the control for a balance that moves on its own.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any

from gflow_cli.config import get_settings

_ARMS = (
    ("A", "720p", "omni_1_2_flash"),
    ("B", "720p", "veo_3_1_lite"),
    ("C", "270p", "veo_3_1_lite"),
)
_TRIES = 8
_SETTLE_S = 30


def _gflow(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed executable; arguments are constructed here
        [sys.executable, "-m", "gflow_cli", *args], capture_output=True, text=True, check=False
    )


def _balance() -> int:
    proc = _gflow("credits", "user", "--json")
    if proc.returncode != 0:
        sys.exit(f"credits read failed (exit {proc.returncode})")
    return int(json.loads(proc.stdout)["credits"])


def _clips(profile: str, model: str, skip: int) -> list[tuple[str, str]]:
    with sqlite3.connect(get_settings().resolved_db_path()) as conn:
        rows = conn.execute(
            "SELECT flow_media_id, flow_project_id FROM assets WHERE kind = 'video' "
            "AND profile_name = ? AND model = ? AND flow_project_id IS NOT NULL "
            "ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (profile, model, _TRIES, skip),
        ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def _arm(name: str, scale: str, model: str, profile: str, out: str, skip: int) -> dict[str, Any]:
    before = _balance()
    for media_id, project_id in _clips(profile, model, skip):
        proc = _gflow(
            *("video", "upscale", media_id, "--scale", scale, "--project", project_id),
            *("--out", out, "--json"),
        )
        if proc.returncode == 22:
            continue
        after = _balance()
        time.sleep(_SETTLE_S)
        settled = _balance()
        payload = json.loads(proc.stdout) if proc.stdout.lstrip().startswith("{") else {}
        return {
            "arm": name,
            "clip": media_id[:8],
            "scale": scale,
            "model": model,
            "exit": proc.returncode,
            "route": payload.get("route"),
            "bytes": payload.get("bytes"),
            "before": before,
            "after": after,
            "after_30s": settled,
            "measured": proc.returncode == 0,
        }
    return {"arm": name, "scale": scale, "model": model, "measured": False}


def main() -> None:
    profile = os.environ.get("GFLOW_CLI_PROFILE", "").strip()
    if not profile:
        sys.exit("set GFLOW_CLI_PROFILE")
    parser = argparse.ArgumentParser()
    parser.add_argument("arms", nargs="*", default=[a[0] for a in _ARMS])
    parser.add_argument("--skip", type=int, default=0)
    parser.add_argument("--drift", action="store_true")
    args = parser.parse_args()
    if args.drift:
        first = _balance()
        time.sleep(60)
        print(json.dumps({"arm": "drift", "before": first, "after_60s": _balance()}), flush=True)
    with tempfile.TemporaryDirectory() as out:
        for name, scale, model in _ARMS:
            if name in args.arms:
                print(json.dumps(_arm(name, scale, model, profile, out, args.skip)), flush=True)


if __name__ == "__main__":
    main()
