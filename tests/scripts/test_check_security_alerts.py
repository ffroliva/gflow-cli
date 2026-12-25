"""The Security page gate: what counts as undecided, and that an unread source fails."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from typing import Any

import pytest

from scripts.ci import check_security_alerts as gate

NOW = datetime(2026, 1, 15, tzinfo=UTC)
OLD, NEW = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"


def _undecided(source: str, item: dict[str, Any]) -> list[str]:
    return gate.undecided(source, [item], now=NOW, days=14)


def test_an_alert_is_late_from_the_last_day_of_the_grace_period() -> None:
    assert _undecided("code-scanning", {"number": 3, "created_at": OLD}) == ["3"]
    assert _undecided("code-scanning", {"number": 3, "created_at": NEW}) == []


@pytest.mark.parametrize(("patched", "late"), [({"identifier": "2.0"}, ["7"]), (None, [])])
def test_a_dependency_alert_waits_for_a_release_that_fixes_it(
    patched: dict[str, str] | None, late: list[str]
) -> None:
    item = {
        "number": 7,
        "created_at": OLD,
        "security_vulnerability": {"first_patched_version": patched},
    }
    assert _undecided("dependabot", item) == late


@pytest.mark.parametrize(
    ("state", "late"),
    [("draft", ["GHSA-x"]), ("triage", ["GHSA-x"]), ("published", []), ("closed", [])],
)
def test_only_an_open_advisory_needs_a_decision(state: str, late: list[str]) -> None:
    assert _undecided("advisories", {"ghsa_id": "GHSA-x", "state": state, "created_at": OLD}) == (
        late
    )


@pytest.mark.parametrize(
    ("patched", "late"), [("1.2.0", []), ("1.1.0", ["GHSA-x"]), (None, ["GHSA-x"])]
)
def test_only_a_draft_the_release_being_cut_fixes_may_wait(
    patched: str | None, late: list[str]
) -> None:
    draft = {
        "ghsa_id": "GHSA-x",
        "state": "draft",
        "created_at": OLD,
        "vulnerabilities": [{"patched_versions": patched}],
    }
    found = gate.undecided("advisories", [draft], now=NOW, days=14, releasing="1.2.0")
    assert found == late


def test_a_source_that_cannot_be_read_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(source: str) -> list[dict[str, Any]]:
        if source == "dependabot":
            raise subprocess.CalledProcessError(1, "gh")
        return []

    monkeypatch.setattr(gate, "fetch", refuse)
    assert gate.main([]) == 1
    assert "dependabot: could not be read" in capsys.readouterr().out
    assert gate.main(["--source", "code-scanning"]) == 0
