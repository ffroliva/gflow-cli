#!/usr/bin/env python3
"""#1554 spike (0 credits; the face-prompt shape spends image quota): do the `gflow character`
commands behave the same in a headless Chrome as in a headed one?

Question
--------
``character create`` (from local files, or from a face prompt that Flow's character editor
generates), ``character list``, ``show`` and ``rm`` each open ``FlowApiClient``, which launches
Chrome headed under ``auto`` today. Does each step behave the same headless?

Method
------
The real CLI, as a subprocess, once per mode (headless first, then the headed control), with
``GFLOW_CLI_BROWSER_VISIBILITY`` set to the mode. Each run, on one project:

1. ``create --image <jpg> --name <n>-file --json`` (file-built: uploads, creates the entity)
2. ``create --face-prompt ... --name <n>-gen --json`` (only with ``--face-prompt``; drives the
   character editor and generates the portrait, spending image quota)
3. ``list --json``: the created characters are listed
4. ``show --name <n>-file --json``
5. ``rm --name <n>-file --yes --json`` (and ``<n>-gen``), then ``list --json``: none remains

Pre-registered readings (written before the first run)
------------------------------------------------------
| Headless | Headed | Reading |
|---|---|---|
| every step exit 0, final list clean | same | same behaviour: headless under ``auto`` |
| a step fails | every step passes | that shape stays headed; record the step and error |
| any | a step fails | the control failed: unmeasured for that step |

Usage::

    uv run python scripts/dev/spike_headless_character.py --profile <name> \
        --project <project id> --image <portrait.jpg> [--face-prompt "..."]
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
    return proc.returncode, proc.stdout + proc.stderr[-400:], round(time.monotonic() - started, 1)


def _names(out: str) -> set[str] | None:
    """The listed names, or None when the reply holds no parseable JSON document."""
    try:
        data, _ = json.JSONDecoder().raw_decode(out[out.index("{") :])
    except ValueError:
        return None
    chars = data.get("characters", []) if isinstance(data, dict) else []
    return {str(c.get("display_name") or c.get("name")) for c in chars if isinstance(c, dict)}


def _run_mode(mode: str, args: argparse.Namespace) -> list[dict[str, Any]]:
    scope = ["--project", args.project, "--profile", args.profile]
    base = f"spike-{mode}-{int(time.time())}"
    made = [f"{base}-file"]
    steps: list[tuple[str, list[str]]] = [
        ("create file", ["character", "create", "--image", args.image, "--name", made[0], *scope]),
    ]
    if args.face_prompt:
        made.append(f"{base}-gen")
        steps.append(
            (
                "create face-prompt",
                ["character", "create", "--face-prompt", args.face_prompt, "--name", made[1]]
                + scope,
            )
        )
    steps += [
        ("list after", ["character", "list", "--json", *scope]),
        ("show", ["character", "show", "--name", made[0], "--json", *scope]),
    ]
    for n in made:
        steps.append((f"rm {n}", ["character", "rm", "--name", n, "--yes", "--json", *scope]))
    steps.append(("list final", ["character", "list", "--json", *scope]))
    records: list[dict[str, Any]] = []
    for name, argv in steps:
        if name.startswith("create"):
            argv = [*argv, "--json"]
        code, out, secs = _gflow(argv, mode)
        record: dict[str, Any] = {"mode": mode, "step": name, "exit": code, "seconds": secs}
        names = _names(out) if code == 0 and name.startswith("list") else None
        if name == "list after":
            record["ok"] = names is not None and set(made) <= names
        elif name == "list final":
            record["ok"] = names is not None and not (set(made) & names)
        else:
            record["ok"] = code == 0
        if not record["ok"]:
            record["tail"] = out[-400:]
        print(json.dumps(record), flush=True)
        records.append(record)
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--image", required=True, help="a local portrait image")
    parser.add_argument("--face-prompt", default=None, help="also run the generated-face shape")
    args = parser.parse_args()
    results = [r for mode in ("headless", "headed") for r in _run_mode(mode, args)]
    for mode in ("headless", "headed"):
        ok = sum(r["ok"] for r in results if r["mode"] == mode)
        total = sum(1 for r in results if r["mode"] == mode)
        print(f"{mode}: {ok}/{total} steps")


if __name__ == "__main__":
    main()
