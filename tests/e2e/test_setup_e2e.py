"""Real child commands. Only the terminal input is scripted.

Run with -s and GFLOW_CLI_E2E_SETUP_LOGIN=1 to complete Chrome sign-in
interactively in a disposable profile. No generated media or upload terms.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from click.testing import CliRunner
from pytest_bdd import given, scenarios, then, when

from gflow_cli import cli_setup, profile_store
from gflow_cli.cli import main
from gflow_cli.config import reset_settings

scenarios("../features/setup.feature")

_LOGIN_ENABLED = os.getenv("GFLOW_CLI_E2E_SETUP_LOGIN") == "1"


@given("a disposable gflow home with Chrome and a display", target_fixture="steps_run")
def fresh_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith("GFLOW_CLI_") or name == "CI":
            monkeypatch.delenv(name)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GFLOW_CLI_TELEMETRY", "0")
    monkeypatch.setenv("GFLOW_CLI_UPDATE_CHECK", "0")
    reset_settings()
    if not cli_setup.has_display() or not cli_setup.find_chrome_executable():
        pytest.skip("Chrome and a display required")
    monkeypatch.setattr(cli_setup, "is_interactive_terminal", lambda: True)
    steps: list[tuple[str, ...]] = []
    run = cli_setup._run_child

    def record(*args: str) -> int:
        assert args == ("doctor",) or (
            _LOGIN_ENABLED and args == ("auth", "login", "--browser", "chrome")
        )
        steps.append(args)
        return run(*args)

    monkeypatch.setattr(cli_setup, "_run_child", record)
    return steps


@when("the owner accepts sign-in and skips assistants")
def accept() -> None:
    if not _LOGIN_ENABLED:
        pytest.skip("Set GFLOW_CLI_E2E_SETUP_LOGIN=1 and complete the disposable Chrome login")
    result = CliRunner().invoke(main, ["setup"], input="y\n\n")
    assert result.exit_code in (0, 33), result.output


@when("the owner declines sign-in and skips assistants")
def decline() -> None:
    result = CliRunner().invoke(main, ["setup"], input="n\n\n")
    assert result.exit_code in (0, 33), result.output
    assert "Sign in to Google Flow" in result.output


@then("Chrome login succeeds once before diagnostics")
def signed_in(steps_run: list[tuple[str, ...]]) -> None:
    assert steps_run == [("auth", "login", "--browser", "chrome"), ("doctor",)]
    assert profile_store.has_any_profiles()


@then("only diagnostics run and the home has no profiles")
def skipped(steps_run: list[tuple[str, ...]]) -> None:
    assert steps_run == [("doctor",)]
    assert not profile_store.has_any_profiles()
