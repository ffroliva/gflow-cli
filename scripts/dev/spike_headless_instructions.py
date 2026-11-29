#!/usr/bin/env python3
"""#1554 spike ($0, 0 generations): do the `gflow instructions` commands behave the same in a
headless Chrome as in a headed one?

Question
--------
Every ``gflow instructions`` subcommand opens ``FlowApiClient`` (a Chrome window, headed under
``auto`` today) and then sends requests from the page's context: the brief is read from the
``flow.projectInitialData`` tRPC query, written with ``PATCH /v1/projects/{id}/agentInfo``, and
a local ``--ref`` image is uploaded with ``POST /v1/flow/uploadImage``. No step clicks the UI or
mints a reCAPTCHA token. Does the same sequence work headless?

Method
------
The real CLI, as a subprocess, once per mode (headless first, then the headed control), with
``GFLOW_CLI_BROWSER_VISIBILITY`` set to the mode. Each run, on one project:

1. ``list --json`` (read)
2. ``add <title> --text ...`` (plain card)
3. ``add <title>-uuid --text ... --ref <asset uuid>`` (in-project image reference)
4. ``add <title>-file --text ... --ref <local image>`` (upload, then reference)
5. ``disable <title>``, then ``enable <title>``
6. ``list --json``: the three cards are present, the first enabled
7. ``rm`` each card, then ``list --json``: none of them remains

``toggle-mode`` is excluded: it flips the project's Agent mode, which this spike does not need
to change; it sends the same ``agentInfo`` PATCH with only the ``enabled`` mask.

Cost: 0 credits, 0 quota. Step 4 leaves one uploaded image in the project's library.

Pre-registered readings (written before the first run)
------------------------------------------------------
| Headless | Headed | Reading |
|---|---|---|
| every step exit 0, final list clean | same | same behaviour: headless under ``auto`` |
| a step fails | every step passes | headless differs: stays headed; record the step and error |
| any | a step fails | the control failed: unmeasured for that step |
| only step 4 fails headless | passes | local ``--ref`` stays headed; the rest may not |

Usage::

    uv run python scripts/dev/spike_headless_instructions.py --profile <name> \
        --project <project id> --asset <image uuid in that project> --image <local.jpg>
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from typing import Any


def _gflow(args: list[str], mode: str) -> tuple[int, str, float]:
    env = {**os.environ, "GFLOW_CLI_BROWSER_VISIBILITY": mode, "PYTHONUTF8": "1"}
    started = time.monotonic()
    proc = subprocess.run(  # noqa: S603 - fixed argv, the spike's own CLI
        [sys.executable, "-m", "gflow_cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    return proc.returncode, proc.stdout, round(time.monotonic() - started, 1)


def _titles(stdout: str) -> dict[str, bool] | None:
    """The listed titles, or None for a non-JSON reply (cleanup still continues)."""
    try:
        data: Any = json.loads(stdout[stdout.index("{") :])
    except ValueError:
        return None
    cards = data.get("cards", []) if isinstance(data, dict) else []
    return {c.get("title"): bool(c.get("enabled")) for c in cards if isinstance(c, dict)}


def _run_mode(mode: str, args: argparse.Namespace) -> list[dict[str, Any]]:
    scope = ["--project", args.project, "--profile", args.profile]
    base = f"spike-{mode}-{int(time.time())}"
    steps: list[tuple[str, list[str]]] = [
        ("list", ["instructions", "list", "--json", *scope]),
        ("add plain", ["instructions", "add", base, "--text", "spike card", *scope]),
        (
            "add uuid ref",
            ["instructions", "add", f"{base}-uuid", "--text", "spike", "--ref", args.asset, *scope],
        ),
        (
            "add file ref",
            ["instructions", "add", f"{base}-file", "--text", "spike", "--ref", args.image, *scope],
        ),
        ("disable", ["instructions", "disable", base, *scope]),
        ("enable", ["instructions", "enable", base, *scope]),
        ("list after", ["instructions", "list", "--json", *scope]),
        ("rm plain", ["instructions", "rm", base, *scope]),
        ("rm uuid", ["instructions", "rm", f"{base}-uuid", *scope]),
        ("rm file", ["instructions", "rm", f"{base}-file", *scope]),
        ("list final", ["instructions", "list", "--json", *scope]),
    ]
    records: list[dict[str, Any]] = []
    for name, argv in steps:
        code, out, secs = _gflow(argv, mode)
        record: dict[str, Any] = {"mode": mode, "step": name, "exit": code, "seconds": secs}
        titles = _titles(out) if code == 0 and name.startswith("list") else None
        if name == "list after":
            expected = (base, f"{base}-uuid", f"{base}-file")
            record["ok"] = titles is not None and all(t in titles for t in expected)
            record["ok"] = record["ok"] and titles is not None and titles.get(base) is True
        elif name == "list final":
            record["ok"] = titles is not None and not any(t.startswith(base) for t in titles)
        else:
            record["ok"] = code == 0
        if not record["ok"]:
            record["tail"] = out[-300:]
        print(json.dumps(record), flush=True)
        records.append(record)
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--asset", required=True, help="an image uuid already in the project")
    parser.add_argument("--image", required=True, help="a local image file for the upload ref")
    args = parser.parse_args()
    results = [r for mode in ("headless", "headed") for r in _run_mode(mode, args)]
    for mode in ("headless", "headed"):
        ok = sum(r["ok"] for r in results if r["mode"] == mode)
        total = sum(1 for r in results if r["mode"] == mode)
        print(f"{mode}: {ok}/{total} steps")


if __name__ == "__main__":
    main()
