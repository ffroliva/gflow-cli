#!/usr/bin/env python3
"""Take a dependency's security fix without a person, and fail when that did not happen.

``audit REPORT`` judges a ``pip-audit -f json`` report. A vulnerability no release fixes is a
warning: there is nothing to install, and the open Dependabot alert keeps tracking it. A fix is
a warning for ``GRACE`` and an error afterwards, so no exception list needs maintenance.

``merge`` takes the first open Dependabot pull request on ``develop`` that passes every rule in
:func:`refusal` and whose required checks are green. Everything else stays open for a person:
ordinary updates, major versions, browser drivers, grouped updates, and lock files other than
the root ``uv.lock``, which is the only one CI installs and audits.

Standard library only; ``merge`` calls ``gh``, PyPI and OSV.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

REPO = "ffroliva/gflow-cli"
BASE = "develop"
LOCK = "uv.lock"
BOT = "dependabot[bot]"
# A driver bump has broken generation (#1319, #1324); driver_watch.py announces those.
DRIVERS = {"playwright", "patchright"}
# A hijacked release is usually found and removed within hours, and CI cannot recognise one.
MIN_AGE = timedelta(days=1)
# MIN_AGE, plus time for Dependabot to open the pull request and for its checks.
GRACE = timedelta(days=3)

Released = Callable[[str, str], datetime | None]


def _fetch(url: str, body: dict[str, Any] | None = None) -> Any:
    data = json.dumps(body).encode() if body else None
    with urllib.request.urlopen(url, data=data, timeout=30) as response:  # noqa: S310 - https only
        return json.load(response)


def released(name: str, version: str) -> datetime | None:
    """When PyPI received *version*; None when it is absent, yanked or has no files."""
    try:
        files = _fetch(f"https://pypi.org/pypi/{name}/{version}/json")["urls"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not files or any(f["yanked"] for f in files):
        return None
    return max(datetime.fromisoformat(f["upload_time_iso_8601"]) for f in files)


def vulnerabilities(name: str, version: str) -> set[str]:
    """OSV ids for one version. OSV matches names in any case and omits withdrawn entries."""
    query = {"version": version, "package": {"name": name, "ecosystem": "PyPI"}}
    reply = _fetch("https://api.osv.dev/v1/query", query)
    if reply.get("next_page_token"):
        raise RuntimeError(f"OSV returned a partial answer for {name} {version}")
    return {v["id"] for v in reply.get("vulns", [])}


def audit(
    report: dict[str, Any], *, released: Released, now: datetime
) -> tuple[list[str], list[str]]:
    """(errors, warnings) for a pip-audit report."""
    if not report["dependencies"]:
        return ["pip-audit reported no dependency at all"], []
    errors, warnings = [], []
    for dep in report["dependencies"]:
        if "skip_reason" in dep:
            errors.append(f"{dep['name']} was not audited: {dep['skip_reason']}")
            continue
        for vuln in dep["vulns"]:
            what = f"{dep['name']} {dep['version']} {vuln['id']}"
            dates = [d for v in vuln["fix_versions"] if (d := released(dep["name"], v))]
            if not dates:
                warnings.append(f"{what}: no fixed release yet")
            elif now - min(dates) < GRACE:
                warnings.append(f"{what}: fixed on {min(dates):%Y-%m-%d}, update expected")
            else:
                errors.append(f"{what}: fixed since {min(dates):%Y-%m-%d} and still installed")
    return errors, warnings


def locked(text: str) -> dict[str, set[str]]:
    """Every package of a ``uv.lock`` with its versions; the project itself may have none."""
    found: dict[str, set[str]] = {}
    for package in tomllib.loads(text)["package"]:
        found.setdefault(package["name"], set()).add(package.get("version", ""))
    return found


def refusal(
    *,
    files: list[str],
    commits: list[dict[str, Any]],
    before: dict[str, set[str]],
    after: dict[str, set[str]],
    vulnerabilities: Callable[[str, str], set[str]],
    released: Released,
    now: datetime,
) -> str | None:
    """Why a person must decide, or None when the pull request is a plain security fix."""
    if files != [LOCK]:
        return f"changes files other than {LOCK}"
    if len(commits) != 1:
        return "has more than one commit"
    commit = commits[0]
    if (commit["author"] or {}).get("login") != BOT or not commit["commit"]["verification"][
        "verified"
    ]:
        return "has a commit Dependabot did not sign"
    changed = [n for n in before.keys() | after.keys() if before.get(n) != after.get(n)]
    if len(changed) != 1:
        return f"changes {len(changed)} packages"
    name = changed[0]
    if name in DRIVERS:
        return f"{name} is a browser driver"
    old, new = before.get(name, set()), after.get(name, set())
    if len(old) != 1 or len(new) != 1:
        return f"{name} is added, removed or locked in several versions"
    (was,), (becomes,) = old, new
    if was.split(".")[0] != becomes.split(".")[0]:
        return f"{name} {was} -> {becomes} is a major update"
    known, left = vulnerabilities(name, was), vulnerabilities(name, becomes)
    if not known - left:
        return f"{name} {was} -> {becomes} fixes no known vulnerability"
    if left - known:
        return f"{name} {becomes} has vulnerabilities {was} does not"
    date = released(name, becomes)
    if date is None:
        return f"{name} {becomes} is not available on PyPI"
    if now - date < MIN_AGE:
        return f"{name} {becomes} was released less than {MIN_AGE.days} day ago"
    return None


def checks_green(checks: list[dict[str, str]]) -> bool:
    return any(c["bucket"] == "pass" for c in checks) and all(
        c["bucket"] in ("pass", "skipping") for c in checks
    )


def _gh(*args: str, check: bool = True) -> str:
    return subprocess.run(  # noqa: S603 - fixed argv
        ["gh", *args],  # noqa: S607
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        check=check,
        timeout=60,
    ).stdout


def _lock_at(ref: str) -> dict[str, set[str]]:
    raw = "Accept: application/vnd.github.raw"
    return locked(_gh("api", f"repos/{REPO}/contents/{LOCK}?ref={ref}", "-H", raw))


def pull_refusal(number: int, head: str, *, now: datetime) -> str | None:
    files = json.loads(_gh("api", f"repos/{REPO}/pulls/{number}/files?per_page=100"))
    names = [f["filename"] for f in files]
    if names != [LOCK]:  # before reading locks that did not change
        return f"changes files other than {LOCK}"
    commits = json.loads(_gh("api", f"repos/{REPO}/pulls/{number}/commits"))
    return refusal(
        files=names,
        commits=commits,
        before=_lock_at(commits[0]["parents"][0]["sha"]),
        after=_lock_at(head),
        vulnerabilities=vulnerabilities,
        released=released,
        now=now,
    )


def merge(*, dry_run: bool) -> None:
    """Merge at most one: the next one must be checked against the new ``develop``."""
    selector = ("--author", "app/dependabot", "--base", BASE, "--state", "open")
    fields = "number,headRefOid,isCrossRepository"
    for pull in json.loads(_gh("pr", "list", "-R", REPO, *selector, "--json", fields)):
        number, head = pull["number"], pull["headRefOid"]
        if pull["isCrossRepository"]:
            reason: str | None = "comes from a fork"
        else:
            reason = pull_refusal(number, head, now=datetime.now(UTC))
        if reason is None:
            # `gh pr checks` exits non-zero while a check is pending or failed; the list decides.
            required = ("--required", "--json", "bucket")
            listed = _gh("pr", "checks", str(number), "-R", REPO, *required, check=False)
            if not checks_green(json.loads(listed or "[]")):
                reason = "is waiting for its required checks"
        if reason:
            print(f"#{number} stays open: {reason}")
            continue
        print(f"#{number} is a security fix with green checks{' (dry run)' if dry_run else ''}")
        if not dry_run:
            pin = ("--match-head-commit", head)
            _gh("pr", "merge", str(number), "-R", REPO, "--squash", *pin)
            # A merge made with the workflow token starts no push workflow, so ask for CI.
            _gh("workflow", "run", "ci.yml", "-R", REPO, "--ref", BASE)
        return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("audit").add_argument("report", type=Path)
    commands.add_parser("merge").add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "merge":
        merge(dry_run=args.dry_run)
        return 0
    report = json.loads(args.report.read_text(encoding="utf-8"))
    errors, warnings = audit(report, released=released, now=datetime.now(UTC))
    for text in warnings:
        print(f"::warning::{text}")
    for text in errors:
        print(f"::error::{text}")
    print(f"{len(report['dependencies'])} dependencies, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
