"""Unit tests for scripts/ci/dependency_fixes.py. Offline: no PyPI, no OSV, no `gh`."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.ci import dependency_fixes as df

NOW = datetime(2026, 12, 23, tzinfo=UTC)
SIGNED = {"author": {"login": df.BOT}, "commit": {"verification": {"verified": True}}}
UNSIGNED = {"author": {"login": df.BOT}, "commit": {"verification": {"verified": False}}}
PERSON = {"author": {"login": "someone"}, "commit": {"verification": {"verified": True}}}


def _report(*fixes: str) -> dict[str, Any]:
    vuln = {"id": "CVE-1", "fix_versions": list(fixes)}
    return {"dependencies": [{"name": "pillow", "version": "13.0.0", "vulns": [vuln]}]}


def _audit(report: dict[str, Any], age: timedelta | None = None) -> tuple[list[str], list[str]]:
    return df.audit(report, released=lambda *_: None if age is None else NOW - age, now=NOW)


def test_a_vulnerability_without_a_fix_is_a_warning() -> None:
    errors, warnings = _audit(_report())
    assert not errors
    assert "no fixed release" in warnings[0]


@pytest.mark.parametrize(("age", "fails"), [(timedelta(days=2), False), (df.GRACE, True)])
def test_a_fix_fails_the_audit_only_after_the_grace_period(age: timedelta, fails: bool) -> None:
    errors, warnings = _audit(_report("13.0.1"), age)
    assert (bool(errors), bool(warnings)) == (fails, not fails)


def test_an_audit_that_read_nothing_fails() -> None:
    assert _audit({"dependencies": []})[0]
    assert _audit({"dependencies": [{"name": "x", "skip_reason": "not on PyPI"}]})[0]


@pytest.mark.parametrize(("age", "code"), [(1, 0), (30, 1)])
def test_the_audit_command_reports_its_verdict_as_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age: int, code: int
) -> None:
    report = tmp_path / "audit.json"
    report.write_text(json.dumps(_report("13.0.1")), encoding="utf-8")
    monkeypatch.setattr(df, "released", lambda *_: datetime.now(UTC) - timedelta(days=age))
    assert df.main(["audit", str(report)]) == code


def _refusal(**change: Any) -> str | None:
    known = {"13.0.0": {"GHSA-1"}, "13.0.1": set[str]()}
    case: dict[str, Any] = {
        "files": ["uv.lock"],
        "commits": [SIGNED],
        "before": {"pillow": {"13.0.0"}, "click": {"8.2.0"}},
        "after": {"pillow": {"13.0.1"}, "click": {"8.2.0"}},
        "vulnerabilities": lambda _name, version: known.get(version, set()),
        "released": lambda *_: NOW - timedelta(days=2),
        "now": NOW,
    }
    return df.refusal(**(case | change))


def test_a_plain_security_fix_is_accepted() -> None:
    assert _refusal() is None


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"files": ["uv.lock", "src/x.py"]}, "files other than"),
        ({"files": ["website/uv.lock"]}, "files other than"),
        ({"commits": [SIGNED, PERSON]}, "more than one commit"),
        ({"commits": [PERSON]}, "did not sign"),
        ({"commits": [UNSIGNED]}, "did not sign"),
        ({"commits": [SIGNED | {"author": None}]}, "did not sign"),
        ({"after": {"pillow": {"13.0.1"}, "click": {"8.2.1"}}}, "changes 2 packages"),
        ({"after": {"pillow": {"13.0.1"}, "click": {"8.2.0"}, "new": {"1"}}}, "changes 2"),
        ({"before": {"playwright": {"1.61.0"}}, "after": {"playwright": {"1.61.1"}}}, "driver"),
        ({"before": {"pillow": {"13.0.0", "12.0.0"}}, "after": {"pillow": {"13.0.1"}}}, "several"),
        ({"before": {"pillow": {"12.9.0"}}, "after": {"pillow": {"13.0.1"}}}, "major"),
        ({"vulnerabilities": lambda *_: set()}, "fixes no known"),
        ({"vulnerabilities": lambda *_: {"GHSA-1"}}, "fixes no known"),
        ({"vulnerabilities": lambda _n, v: {v}}, "does not"),
        ({"released": lambda *_: None}, "not available"),
        ({"released": lambda *_: NOW - timedelta(hours=23)}, "less than 1 day"),
    ],
)
def test_everything_else_waits_for_a_person(change: dict[str, Any], reason: str) -> None:
    assert reason in (_refusal(**change) or "accepted")


def test_locked_reads_every_version_of_a_package() -> None:
    lock = '[[package]]\nname = "a"\nversion = "1"\n[[package]]\nname = "a"\nversion = "2"\n'
    assert df.locked(lock + '[[package]]\nname = "project"\n') == {"a": {"1", "2"}, "project": {""}}


@pytest.mark.parametrize(
    ("buckets", "green"),
    [
        (["pass", "skipping"], True),
        (["pass", "pending"], False),
        (["pass", "fail"], False),
        (["skipping"], False),
        ([], False),
    ],
)
def test_checks_green(buckets: list[str], green: bool) -> None:
    assert df.checks_green([{"bucket": b} for b in buckets]) is green


def _merge(monkeypatch: pytest.MonkeyPatch, *, bucket: str, dry_run: bool) -> list[str]:
    calls: list[str] = []
    pulls = [
        {"number": n, "headRefOid": f"sha{n}", "isCrossRepository": n == 1} for n in (1, 2, 3, 4)
    ]

    def gh(*args: str, check: bool = True) -> str:
        calls.append(" ".join(args))
        if args[:2] == ("pr", "list"):
            return json.dumps(pulls)
        return json.dumps([{"bucket": bucket}]) if args[:2] == ("pr", "checks") else ""

    monkeypatch.setattr(df, "_gh", gh)
    monkeypatch.setattr(df, "pull_refusal", lambda n, _head, now: "ordinary" if n == 2 else None)
    df.merge(dry_run=dry_run)
    return [c for c in calls if c.startswith(("pr merge", "workflow run"))]


def test_merge_takes_one_fix_at_the_checked_commit_and_starts_ci(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    merged, ci = _merge(monkeypatch, bucket="pass", dry_run=False)
    assert merged.startswith("pr merge 3 ")
    assert "--match-head-commit sha3" in merged
    assert ci.startswith("workflow run ci.yml")


@pytest.mark.parametrize(
    ("bucket", "dry_run"), [("pending", False), ("fail", False), ("pass", True)]
)
def test_merge_does_nothing_without_green_checks_or_in_a_dry_run(
    monkeypatch: pytest.MonkeyPatch, bucket: str, dry_run: bool
) -> None:
    assert _merge(monkeypatch, bucket=bucket, dry_run=dry_run) == []
