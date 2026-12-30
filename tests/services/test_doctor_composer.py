"""`gflow doctor --composer PROJECT_ID` names the composer Flow serves a profile (#1386).

The probe itself is proven in tests/api/transports/test_composer_probe.py; here the
browser read is stubbed so only the finding, the opt-in and the wiring are under test.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli import profile_store
from gflow_cli.cli import main
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.services import doctor

_PROJECT = "11111111-2222-3333-4444-555555555555"


def _stub_read(monkeypatch: pytest.MonkeyPatch, verdict: str) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    async def fake(settings: object, profile: str, project_id: str) -> str:
        calls.append((profile, project_id))
        return verdict

    monkeypatch.setattr(doctor, "read_composer", fake)
    return calls


@pytest.fixture
def named_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profile_store, "resolve_profile", lambda flag: flag or "denon")


@pytest.mark.parametrize(
    ("verdict", "severity"),
    [
        ("classic", "pass"),
        ("direct_command", "info"),
        ("agent_mode", "info"),
        ("agent_panel", "info"),
        ("agent_only", "info"),
        ("unknown", "warn"),
    ],
)
def test_each_verdict_is_one_finding(
    monkeypatch: pytest.MonkeyPatch, named_profile: None, verdict: str, severity: str
) -> None:
    calls = _stub_read(monkeypatch, verdict)

    [finding] = doctor.check_composer(get_settings(), _PROJECT, "alt")

    assert finding.check == "composer.served"
    assert finding.severity == severity
    assert finding.summary.startswith(f"composer={verdict}")
    assert _PROJECT in finding.summary
    assert calls == [("alt", _PROJECT)]


def test_unknown_composer_remediation_mentions_auth_open(
    monkeypatch: pytest.MonkeyPatch, named_profile: None
) -> None:
    _stub_read(monkeypatch, "unknown")

    [finding] = doctor.check_composer(get_settings(), _PROJECT, "alt")

    assert finding.severity == "warn"
    # Only Chrome launched by hand is measured to clear "Confirm it's you" (#2005).
    hint = finding.remediation
    assert hint.index("--user-data-dir") < hint.index("gflow auth open")
    assert "not been measured" in hint
    assert "close it" in hint


def test_no_profile_is_a_warning_and_opens_no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _stub_read(monkeypatch, "classic")

    def none(_flag: str | None) -> str:
        raise profile_store.NoProfilesError

    monkeypatch.setattr(profile_store, "resolve_profile", none)
    [finding] = doctor.check_composer(get_settings(), _PROJECT)
    assert finding.severity == "warn"
    assert "gflow auth login" in finding.remediation
    assert calls == []


def _isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "gflow.db"))
    reset_settings()


@pytest.mark.usefixtures("healthy_doctor_env", "named_profile")
def test_plain_doctor_does_not_probe_the_composer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolated_db(monkeypatch, tmp_path)
    calls = _stub_read(monkeypatch, "classic")
    result = CliRunner().invoke(main, ["doctor"])
    assert result.exit_code == 0, result.output
    assert calls == []
    assert "composer" not in result.output


@pytest.mark.usefixtures("healthy_doctor_env", "named_profile")
def test_doctor_composer_reports_the_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolated_db(monkeypatch, tmp_path)
    calls = _stub_read(monkeypatch, "agent_panel")

    result = CliRunner().invoke(
        main, ["doctor", "--composer", _PROJECT, "--profile", "alt", "--json"]
    )

    assert result.exit_code == 0, result.output  # info does not flip exit 33
    checks = {c["check"]: c for c in json.loads(result.output)["checks"]}
    assert checks["composer.served"]["summary"].startswith("composer=agent_panel")
    assert calls == [("alt", _PROJECT)]


@pytest.mark.usefixtures("healthy_doctor_env", "named_profile")
def test_doctor_composer_unknown_exits_33_in_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _isolated_db(monkeypatch, tmp_path)
    _stub_read(monkeypatch, "unknown")
    result = CliRunner().invoke(main, ["doctor", "--composer", _PROJECT])
    assert result.exit_code == 33, result.output
    assert "== composer ==" in result.output
    assert "[WARN] composer.served: composer=unknown" in result.output


@pytest.mark.usefixtures("healthy_doctor_env", "named_profile")
def test_a_missing_project_reports_flows_own_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from gflow_cli.errors import ConfigurationError

    _isolated_db(monkeypatch, tmp_path)

    async def missing(settings: object, profile: str, project_id: str) -> str:
        raise ConfigurationError(
            detail="Flow answered the project with its project-not-found page",
            remediation_hint="Check the --project id",
        )

    monkeypatch.setattr(doctor, "read_composer", missing)
    result = CliRunner().invoke(main, ["doctor", "--composer", _PROJECT, "--json"])
    assert result.exit_code == 33, result.output
    check = {c["check"]: c for c in json.loads(result.output)["checks"]}["composer.served"]
    assert check["severity"] == "fail"
    assert "project-not-found" in check["summary"]
    assert check["remediation"] == "Check the --project id"
    assert "file an issue" not in check["remediation"]


@pytest.mark.usefixtures("healthy_doctor_env")
def test_profile_without_composer_is_a_usage_error() -> None:
    result = CliRunner().invoke(main, ["doctor", "--profile", "alt"])
    assert result.exit_code == 2, result.output
    assert "--composer" in result.output
