#!/usr/bin/env python3
"""Take a dependency's security fix without a person, and fail when that did not happen.

``audit REPORT`` judges a ``pip-audit -f json`` report. A vulnerability no release fixes is a
warning: there is nothing to install, and the open Dependabot alert keeps tracking it. A fix is
a warning for ``GRACE`` after it can be taken, that is, after both the release and the advisory
are public, and an error afterwards. No exception list needs maintenance.

``merge`` takes the first open Dependabot pull request on ``develop`` that passes every rule in
:func:`refusal` and that GitHub reports as mergeable with every check green. Everything else
stays open for a person: ordinary updates, major versions, browser drivers, grouped updates, and
lock files other than the root ``uv.lock``, which is the only one CI installs and audits.

Standard library only; ``merge`` calls ``gh``, PyPI and OSV.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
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

Date = Callable[[str, str], datetime | None]


def _fetch(url: str, body: dict[str, Any] | None = None) -> Any:
    """The JSON reply, or None when the service does not know the item."""
    data = json.dumps(body).encode() if body else None
    try:
        with urllib.request.urlopen(url, data=data, timeout=30) as response:  # noqa: S310 - https
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def _uploads(name: str, version: str) -> list[dict[str, Any]]:
    return (_fetch(f"https://pypi.org/pypi/{name}/{version}/json") or {"urls": []})["urls"]


def released(name: str, version: str) -> datetime | None:
    """When PyPI received *version*, yanked or not: a yanked fix usually has a successor."""
    dates = [datetime.fromisoformat(f["upload_time_iso_8601"]) for f in _uploads(name, version)]
    return max(dates, default=None)


def installable(name: str, version: str) -> datetime | None:
    """Like :func:`released`, but None for a yanked version."""
    if any(f["yanked"] for f in _uploads(name, version)):
        return None
    return released(name, version)


def disclosed(ids: list[str]) -> datetime | None:
    """When the advisory was published; Dependabot acts on the GHSA entry, so that one first."""
    for vuln_id in sorted(ids, key=lambda i: not i.startswith("GHSA-")):
        if entry := _fetch(f"https://api.osv.dev/v1/vulns/{vuln_id}"):
            return datetime.fromisoformat(entry["published"])
    return None


def _numbers(version: str) -> list[int]:
    """The release number only, without trailing zeros: ``1.4.0.post1`` is ``[1, 4]``."""
    release = re.match(r"\d+(\.\d+)*", version)
    parts = [int(n) for n in release[0].split(".")] if release else []
    while parts and parts[-1] == 0:
        parts.pop()
    return parts


def vulnerabilities(name: str, version: str) -> set[str]:
    """OSV ids for one version. OSV matches names in any case and omits withdrawn entries."""
    query = {"version": version, "package": {"name": name, "ecosystem": "PyPI"}}
    reply = _fetch("https://api.osv.dev/v1/query", query)
    if reply.get("next_page_token"):
        raise RuntimeError(f"OSV returned a partial answer for {name} {version}")
    return {v["id"] for v in reply.get("vulns", [])}


def audit(
    report: dict[str, Any],
    *,
    released: Date,
    disclosed: Callable[[list[str]], datetime | None],
    now: datetime,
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
            # A fix for an older release line is no upgrade.
            newer = [v for v in vuln["fix_versions"] if _numbers(v) >= _numbers(dep["version"])]
            dates = [d for v in newer if (d := released(dep["name"], v))]
            if not dates:
                warnings.append(f"{what}: no fixed release yet")
                continue
            since = max(min(dates), disclosed([vuln["id"], *vuln["aliases"]]) or min(dates))
            if now - since < GRACE:
                warnings.append(f"{what}: fix available since {since:%Y-%m-%d}, update expected")
            else:
                errors.append(f"{what}: fix available since {since:%Y-%m-%d}, still not installed")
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
    released: Date,
    now: datetime,
) -> str | None:
    """Why a person must decide, or None when the pull request is a plain security fix."""
    if files != [LOCK]:
        return f"changes files other than {LOCK}"
    if len(commits) != 1:
        return "has more than one commit"
    commit = commits[0]
    # GitHub signs a Dependabot commit as `web-flow`.
    logins = [(commit[role] or {}).get("login") for role in ("author", "committer")]
    if logins != [BOT, "web-flow"] or not commit["commit"]["verification"]["verified"]:
        return "has a commit Dependabot did not make"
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


def _gh(*args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed argv
        ["gh", *args],  # noqa: S607
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        check=True,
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
        released=installable,
        now=now,
    )


def _merge_state(number: int) -> str:
    """CLEAN: no conflict, no required check missing, and no check pending or failed."""
    state = "UNKNOWN"
    for _ in range(4):  # GitHub computes the state on the first request
        view = _gh("pr", "view", str(number), "-R", REPO, "--json", "mergeStateStatus")
        state = json.loads(view)["mergeStateStatus"]
        if state != "UNKNOWN":
            break
        time.sleep(5)
    return state


def merge(*, dry_run: bool) -> None:
    """Merge at most one: CI runs on ``develop`` before the next one, six hours later."""
    selector = ("--author", "app/dependabot", "--base", BASE, "--state", "open")
    fields = "number,headRefOid"
    for pull in json.loads(_gh("pr", "list", "-R", REPO, *selector, "--json", fields)):
        number, head = pull["number"], pull["headRefOid"]
        reason = pull_refusal(number, head, now=datetime.now(UTC))
        if reason is None:
            state = _merge_state(number)
            reason = None if state == "CLEAN" else f"is not ready to merge ({state})"
        if reason:
            print(f"#{number} stays open: {reason}")
            continue
        print(f"#{number} is a security fix, ready to merge{' (dry run)' if dry_run else ''}")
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
    errors, warnings = audit(report, released=released, disclosed=disclosed, now=datetime.now(UTC))
    for text in warnings:
        print(f"::warning::{text}")
    for text in errors:
        print(f"::error::{text}")
    print(f"{len(report['dependencies'])} dependencies, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
