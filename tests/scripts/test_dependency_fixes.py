"""Unit tests for scripts/ci/dependency_fixes.py. Offline: no PyPI, no OSV, no `gh`."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scripts.ci import dependency_fixes as df

NOW = datetime(2026, 12, 23, tzinfo=UTC)


def _commit(author: str = df.BOT, committer: str = "web-flow", *, verified: bool = True) -> Any:
    return {
        "author": {"login": author},
        "committer": {"login": committer},
        "commit": {"verification": {"verified": verified}},
    }


SIGNED = _commit()


def _report(*fixes: str) -> dict[str, Any]:
    vuln = {"id": "CVE-1", "aliases": ["GHSA-1"], "fix_versions": list(fixes)}
    return {"dependencies": [{"name": "pillow", "version": "13.0.0", "vulns": [vuln]}]}


def _audit(
    report: dict[str, Any], age: timedelta | None = None, *, known_for: timedelta | None = None
) -> tuple[list[str], list[str]]:
    return df.audit(
        report,
        released=lambda *_: None if age is None else NOW - age,
        disclosed=lambda _ids: None if known_for is None else NOW - known_for,
        now=NOW,
    )


def test_a_vulnerability_without_a_fix_is_a_warning() -> None:
    errors, warnings = _audit(_report())
    assert not errors
    assert "no fixed release" in warnings[0]


@pytest.mark.parametrize(("age", "fails"), [(timedelta(days=2), False), (df.GRACE, True)])
def test_a_fix_fails_the_audit_only_after_the_grace_period(age: timedelta, fails: bool) -> None:
    errors, warnings = _audit(_report("13.0.1"), age)
    assert (bool(errors), bool(warnings)) == (fails, not fails)


def test_the_grace_period_starts_when_the_advisory_is_public() -> None:
    old = timedelta(days=30)
    assert not _audit(_report("13.0.1"), old, known_for=timedelta(days=1))[0]
    assert _audit(_report("13.0.1"), old, known_for=old)[0]


@pytest.mark.parametrize(
    ("fix", "is_upgrade"),
    [("12.9.5", False), ("13.0.0.post1", True), ("13", True), ("13.0.10", True)],
)
def test_a_fix_for_an_older_release_line_is_no_upgrade(fix: str, is_upgrade: bool) -> None:
    assert bool(_audit(_report(fix), timedelta(days=30))[0]) is is_upgrade


def test_the_github_advisory_dates_the_disclosure(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = {"GHSA-1": "2026-10-30T23:07:04Z", "CVE-2": "2026-10-15T00:00:00Z"}

    def fetch(url: str) -> dict[str, str] | None:
        published = entries.get(url.rsplit("/", 1)[1])
        return {"published": published} if published else None

    monkeypatch.setattr(df, "_fetch", fetch)
    assert (df.disclosed(["CVE-2", "GHSA-1"]) or NOW).day == 30
    assert (df.disclosed(["CVE-1", "CVE-2"]) or NOW).day == 15
    assert df.disclosed(["CVE-1"]) is None


def test_a_yanked_release_counts_as_a_fix_but_is_never_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upload = {"upload_time_iso_8601": "2026-10-16T22:15:24Z", "yanked": True}
    monkeypatch.setattr(df, "_fetch", lambda _url: {"urls": [upload]})
    assert df.released("x", "1") is not None
    assert df.installable("x", "1") is None
    monkeypatch.setattr(df, "_fetch", lambda _url: {"urls": [upload | {"yanked": False}]})
    assert df.installable("x", "1") == df.released("x", "1")
    monkeypatch.setattr(df, "_fetch", lambda _url: None)
    assert df.installable("x", "1") is None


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
    monkeypatch.setattr(df, "disclosed", lambda _ids: None)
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
        ({"commits": [SIGNED, SIGNED]}, "more than one commit"),
        ({"commits": [_commit(author="someone")]}, "did not make"),
        ({"commits": [_commit(committer="someone")]}, "did not make"),
        ({"commits": [_commit(verified=False)]}, "did not make"),
        ({"commits": [SIGNED | {"author": None}]}, "did not make"),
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


def _merge(monkeypatch: pytest.MonkeyPatch, states: dict[int, str], *, dry_run: bool) -> list[str]:
    """Pull request 1 is an ordinary update; the others are security fixes in the given state."""
    calls: list[str] = []

    def gh(*args: str) -> str:
        calls.append(" ".join(args))
        if args[:2] == ("pr", "list"):
            return json.dumps([{"number": n, "headRefOid": f"sha{n}"} for n in (1, *states)])
        if args[:2] == ("pr", "view"):
            return json.dumps({"mergeStateStatus": states[int(args[2])]})
        return ""

    monkeypatch.setattr(df, "_gh", gh)
    monkeypatch.setattr(df.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(df, "pull_refusal", lambda n, _head, now: "ordinary" if n == 1 else None)
    df.merge(dry_run=dry_run)
    return [c for c in calls if c.startswith(("pr merge", "workflow run"))]


def test_merge_takes_the_first_ready_fix_at_the_checked_commit_and_starts_ci(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    states = {2: "DIRTY", 3: "BLOCKED", 4: "UNSTABLE", 5: "UNKNOWN", 6: "CLEAN", 7: "CLEAN"}
    merged, ci = _merge(monkeypatch, states, dry_run=False)
    assert merged.startswith("pr merge 6 ")
    assert "--match-head-commit sha6" in merged
    assert ci.startswith("workflow run ci.yml")


def test_the_merge_state_is_read_again_while_github_computes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replies = iter(["UNKNOWN", "UNKNOWN", "CLEAN"])
    monkeypatch.setattr(df, "_gh", lambda *_: json.dumps({"mergeStateStatus": next(replies)}))
    monkeypatch.setattr(df.time, "sleep", lambda _seconds: None)
    assert df._merge_state(1) == "CLEAN"


def test_a_dry_run_reports_every_pull_request_and_merges_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _merge(monkeypatch, {2: "CLEAN", 3: "CLEAN"}, dry_run=True) == []
    out = capsys.readouterr().out
    assert all(f"#{n} " in out for n in (1, 2, 3))
