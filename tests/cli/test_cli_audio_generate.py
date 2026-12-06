"""`gflow audio generate` output modes and exit codes (#1797)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main
from gflow_cli.errors import CreditCapExceededError
from gflow_cli.services.sound_generation import SoundOutcome, SoundReport
from gflow_cli.services.sound_plan import Sound


def _report(tmp_path: Path, **overrides: Any) -> SoundReport:
    door, wind = Sound("door", "door", 2.0), Sound("wind", "wind", 3.0)
    report = SoundReport(tmp_path / "plan.toml", tmp_path / "sounds", dry_run=False, spent=20)
    report.outcomes = [
        SoundOutcome(door, tmp_path / "sounds" / "door.mp3", "made"),
        SoundOutcome(wind, tmp_path / "sounds" / "wind.mp3", "skipped"),
    ]
    for name, value in overrides.items():
        setattr(report, name, value)
    return report


@pytest.fixture
def plan(tmp_path: Path) -> Path:
    path = tmp_path / "plan.toml"
    path.write_text('[[sounds]]\nid = "door"\nprompt = "door"\nseconds = 2\n', encoding="utf-8")
    return path


def _invoke(monkeypatch: pytest.MonkeyPatch, report: SoundReport, *args: str) -> Any:
    monkeypatch.setattr("gflow_cli.cli_audio.generate_sounds", lambda *_a, **_k: report)
    return CliRunner().invoke(main, ["audio", "generate", *args])


def test_the_table_summary_names_the_spend_and_manifest(
    tmp_path: Path, plan: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _invoke(monkeypatch, _report(tmp_path), str(plan))
    assert result.exit_code == 0
    assert "Spent 20 credits" in result.stdout
    assert "manifest.json" in result.stdout


def test_a_dry_run_summary_gives_seconds_and_expected_cost(
    tmp_path: Path, plan: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = _report(tmp_path, dry_run=True, expected_cost=50)
    report.outcomes = [SoundOutcome(Sound("d", "d", 5.0), tmp_path / "d.mp3", "planned")]
    result = _invoke(monkeypatch, report, str(plan), "--dry-run")
    assert result.exit_code == 0
    assert "5 s to generate, expected cost 50 credits" in result.stdout


def test_id_output_lists_only_files_on_disk(
    tmp_path: Path, plan: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _invoke(monkeypatch, _report(tmp_path), str(plan), "-o", "id")
    assert result.exit_code == 0
    assert result.stdout.split() == [str(tmp_path / "sounds" / "door.mp3")]


def test_a_halt_in_table_mode_exits_with_the_error_code(
    tmp_path: Path, plan: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    halted = CreditCapExceededError("over the cap", quoted=50, max_credits=30)
    result = _invoke(
        monkeypatch, _report(tmp_path, halted=halted), str(plan), "--max-credits", "30"
    )
    assert result.exit_code == 45
    assert "Spent 20 credits" in result.stdout
    assert "over the cap" in result.stderr


def test_a_missing_plan_is_a_usage_error(tmp_path: Path) -> None:
    result = CliRunner().invoke(main, ["audio", "generate", str(tmp_path / "none.toml")])
    assert result.exit_code == 2


def test_a_halt_under_json_emits_the_error_event(
    tmp_path: Path, plan: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    halted = CreditCapExceededError("over the cap", quoted=50, max_credits=30)
    events: list[tuple[Any, str]] = []
    monkeypatch.setattr(
        "gflow_cli.cli_audio.emit_error_event",
        lambda _log, exc, *, cli_command: events.append((exc, cli_command)),
    )
    result = _invoke(monkeypatch, _report(tmp_path, halted=halted), str(plan), "--json")
    assert result.exit_code == 45
    assert events == [(halted, "audio generate")]
