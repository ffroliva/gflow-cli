#!/usr/bin/env python3
"""Fail while a security item on GitHub waits longer than the grace period for a decision.

GitHub lists Dependabot alerts, code-scanning alerts and draft advisories on the Security
page, and no pull request check reads it. An item is decided once it is fixed, or dismissed
there with a reason; the decision lives on GitHub, never in a second list here.

The release process runs every source with the maintainer's ``gh`` login. The weekly
``deps-watch`` job runs ``--source code-scanning`` only, the one source its token can read.
Its log is public, so the output names an item by number and never describes it. A source
that cannot be read fails the check: silence is not a clean result.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from typing import Any

REPO = "ffroliva/gflow-cli"
SOURCES = {
    "dependabot": "dependabot/alerts?state=open&per_page=100",
    "code-scanning": "code-scanning/alerts?state=open&per_page=100",
    "advisories": "security-advisories?per_page=100",
}


def undecided(
    source: str,
    items: list[dict[str, Any]],
    *,
    now: datetime,
    days: int,
    releasing: str | None = None,
) -> list[str]:
    """The numbers (or advisory ids) of *items* that waited more than *days* for a decision.

    A draft advisory whose patched version is *releasing* may wait: it is published once that
    release is out, and the check runs again then, without this exception.
    """
    late = []
    for item in items:
        if source == "advisories" and item["state"] not in ("draft", "triage"):
            continue
        if releasing and source == "advisories":
            vulnerabilities = item.get("vulnerabilities") or []
            if vulnerabilities and all(v["patched_versions"] == releasing for v in vulnerabilities):
                continue
        # No release fixes it yet, so there is nothing to upgrade to: pip-audit keeps watching.
        if source == "dependabot" and not item["security_vulnerability"]["first_patched_version"]:
            continue
        age = now - datetime.fromisoformat(item["created_at"])
        if age.days >= days:
            late.append(str(item.get("number") or item["ghsa_id"]))
    return late


def fetch(source: str) -> list[dict[str, Any]]:
    result = subprocess.run(  # noqa: S603 - fixed argv
        ["gh", "api", "--paginate", "--slurp", f"repos/{REPO}/{SOURCES[source]}"],  # noqa: S607
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=60,
    )
    return [item for page in json.loads(result.stdout) for item in page]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", choices=SOURCES, action="append")
    parser.add_argument("--days", type=int, default=14, help="grace period (default: 14)")
    parser.add_argument("--releasing", metavar="VERSION", help="the release being cut")
    args = parser.parse_args(argv)
    failed = False
    for source in args.source or SOURCES:
        try:
            late = undecided(
                source,
                fetch(source),
                now=datetime.now(UTC),
                days=args.days,
                releasing=args.releasing,
            )
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            print(f"{source}: could not be read ({type(exc).__name__})")
            failed = True
            continue
        failed = failed or bool(late)
        print(f"{source}: {', '.join(late) or 'nothing'} undecided after {args.days} days")
    if failed:
        print(f"Fix each item, or dismiss it with a reason: https://github.com/{REPO}/security")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
