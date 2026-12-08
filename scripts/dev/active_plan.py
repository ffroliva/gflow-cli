#!/usr/bin/env python3
"""
Print a compact summary of the currently active plan.

Priority chain:
  1. --feature <name>  match against .local/plans/ of the main checkout, then the older
                       plans tracked in docs/superpowers/plans/
  2. PLAN.md           root roadmap — first phase without DONE/COMPLETE/BACKLOG marker

Superpowers plans are NOT auto-picked by mtime: `git checkout` resets all
file timestamps to the checkout moment, so mtime is not a reliable
"active plan" signal. Pass --feature when you want a specific superpowers
plan; otherwise the root PLAN.md is the source of truth for the current phase.

Output is intentionally compact: only the relevant chunk enters the agent's context.
Run directly or via the /gflow:status, /gflow:next, or /gflow:active slash commands.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

# Windows consoles default to cp1252, which cannot encode the arrows/emoji
# used in PLAN.md — reconfigure stdout so the script works without a
# PYTHONUTF8=1 prefix (bit the /gflow:plan flow on 2026-06-11).
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]

ROOT = Path(__file__).resolve().parents[2]
SUPERPOWERS_DIR = ROOT / "docs" / "superpowers" / "plans"


def _main_checkout() -> Path:
    """The main checkout, whose untracked .local/ every worktree of the clone shares."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            cwd=ROOT,
        )
    except (subprocess.CalledProcessError, OSError):
        return ROOT
    return Path(out.stdout.strip()).parent


#: New plans live in .local/plans/ (untracked, decision of 2026-12-07); older ones stay tracked.
PLAN_DIRS = (_main_checkout() / ".local" / "plans", SUPERPOWERS_DIR)
ROOT_PLAN = ROOT / "PLAN.md"

_DONE_MARKERS = re.compile(r"✅|DONE|COMPLETE|BACKLOG", re.IGNORECASE)
_UNCHECKED = re.compile(r"^\s*-\s*\[\s*\]")
_CHECKED = re.compile(r"^\s*-\s*\[[xX]\]")
_TASK_HEADING = re.compile(r"^###\s+Task\s+\d+")
_PHASE_HEADING = re.compile(r"^##\s+Phase\s+\d+")
_SECTION_H2 = re.compile(r"^##\s+")


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def _superpowers_candidates() -> list[Path]:
    """All non-orchestration plan files: each directory in PLAN_DIRS order, newest first."""
    candidates: list[Path] = []
    for plan_dir in PLAN_DIRS:
        if not plan_dir.exists():
            continue
        found: list[Path] = []
        for p in plan_dir.iterdir():
            if p.is_file() and p.suffix == ".md" and "orchestration" not in p.name:
                found.append(p)
            elif p.is_dir():
                sub = p / "PLAN.md"
                if sub.exists():
                    found.append(sub)
        # Sorted per directory, so a local plan always precedes a tracked one.
        candidates += sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates


def _find_plan(feature: str | None) -> Path | None:
    """Find a superpowers plan by --feature name.

    Returns None unless --feature is passed AND a matching plan exists.
    Default behaviour (no --feature) falls through to the root PLAN.md so the
    output is grounded in the maintained roadmap rather than mtime-luck.
    """
    if not feature:
        return None
    candidates = _superpowers_candidates()
    if not candidates:
        return None
    slug = feature.lower().replace(" ", "-").replace("_", "-")
    matches = [p for p in candidates if slug in str(p).lower()]
    if not matches:
        return None
    return matches[0]


# ---------------------------------------------------------------------------
# Superpowers plan extraction
# ---------------------------------------------------------------------------


def _summarise_superpowers(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()

    title = next((ln.lstrip("# ").strip() for ln in lines if ln.startswith("# ")), path.stem)

    goal = ""
    for line in lines:
        if line.startswith("**Goal:**"):
            goal = line.replace("**Goal:**", "").strip()
            break

    checked = sum(1 for ln in lines if _CHECKED.match(ln))
    unchecked = sum(1 for ln in lines if _UNCHECKED.match(ln))
    total = checked + unchecked

    # Find the task section containing the first unchecked step.
    first_unchecked_idx: int | None = None
    for i, line in enumerate(lines):
        if _UNCHECKED.match(line):
            first_unchecked_idx = i
            break

    header = [
        f"Plan : {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}",
        f"Title: {title}",
    ]
    if goal:
        header.append(f"Goal : {goal}")
    header.append(f"Progress: {checked}/{total} steps complete, {unchecked} remaining")

    if first_unchecked_idx is None:
        return "\n".join(header) + "\n\nAll steps complete."

    # Walk back to find the enclosing ### Task heading.
    task_start = first_unchecked_idx
    for j in range(first_unchecked_idx - 1, -1, -1):
        if _TASK_HEADING.match(lines[j]) or _PHASE_HEADING.match(lines[j]):
            task_start = j
            break

    # Walk forward to the next ### or ## heading to close the block.
    task_end = len(lines)
    for k in range(task_start + 1, len(lines)):
        if (
            _TASK_HEADING.match(lines[k])
            or _PHASE_HEADING.match(lines[k])
            or _SECTION_H2.match(lines[k])
        ):
            task_end = k
            break

    block = "\n".join(lines[task_start:task_end]).rstrip()
    return "\n".join(header) + f"\n\n--- Next task ---\n{block}"


# ---------------------------------------------------------------------------
# PLAN.md extraction
# ---------------------------------------------------------------------------


def _summarise_root_plan() -> str:
    if not ROOT_PLAN.exists():
        return "PLAN.md not found."

    lines = ROOT_PLAN.read_text(encoding="utf-8").splitlines()

    # Find the first ### Phase heading that has no DONE/COMPLETE/BACKLOG marker.
    phase_start = -1
    for i, line in enumerate(lines):
        if line.startswith("### Phase") and not _DONE_MARKERS.search(line):
            phase_start = i
            break

    if phase_start == -1:
        return "Plan: PLAN.md\n\nAll phases appear complete or deferred to backlog."

    # Close at the next ### or ## heading.
    phase_end = len(lines)
    for k in range(phase_start + 1, len(lines)):
        if lines[k].startswith("### ") or lines[k].startswith("## "):
            phase_end = k
            break

    block = "\n".join(lines[phase_start:phase_end]).rstrip()
    return f"Plan: PLAN.md\n\n{block}"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Print the active plan summary (compact — for agent context)."
    )
    parser.add_argument(
        "--feature",
        "-f",
        metavar="NAME",
        help="Feature name to match against .local/plans/ and docs/superpowers/plans/",
    )
    args = parser.parse_args()

    if args.feature:
        plan_path = _find_plan(args.feature)
        if plan_path:
            print(_summarise_superpowers(plan_path))
            return
        print(f"No superpowers plan matches --feature {args.feature!r}; falling back to PLAN.md.\n")
    print(_summarise_root_plan())


if __name__ == "__main__":
    main()
