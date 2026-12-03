"""Offline BDD coverage for the ``gflow config`` command group (#1726)."""

from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.cli import main
from gflow_cli.config import reset_settings
from gflow_cli.services.config_keys import is_gflow_key

scenarios("config.feature")


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """An empty home and working directory, with the gflow environment scrubbed."""
    for name in list(os.environ):
        if is_gflow_key(name) or name.upper() == "DO_NOT_TRACK":
            monkeypatch.delenv(name)
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_UPDATE_CHECK", "0")
    monkeypatch.chdir(work)
    reset_settings()
    yield {"home_env": home / ".env", "local_env": work / ".env"}
    reset_settings()


@given("an empty gflow home")
def empty_home(case: dict[str, Any]) -> None:
    assert not case["home_env"].exists()


@given(parsers.parse('the home .env contains "{line}" with CRLF line endings and a comment'))
def crlf_home_env(case: dict[str, Any], line: str) -> None:
    raw = f"# kept comment\r\n{line}\r\n".encode()
    case["home_env"].write_bytes(raw)
    case["before"] = raw


@given(parsers.parse('the current directory .env contains "{line}"'))
def local_env(case: dict[str, Any], line: str) -> None:
    case["local_env"].write_text(f"{line}\n", encoding="utf-8")
    reset_settings()


@given(parsers.parse('"{command}" exits 11'))
def command_blocked(case: dict[str, Any], command: str) -> None:
    result = CliRunner().invoke(main, shlex.split(command)[1:])
    assert result.exit_code == 11, result.output


@when(parsers.parse('I run "{command}"'))
def run_command(case: dict[str, Any], command: str) -> None:
    args = shlex.split(command)
    assert args[0] == "gflow"
    case["result"] = CliRunner().invoke(main, args[1:])


@then(parsers.parse("the exit code is {code:d}"))
def exit_code(case: dict[str, Any], code: int) -> None:
    result = case["result"]
    assert result.exit_code == code, result.output


@then(parsers.parse('the output does not contain "{text}"'))
def output_lacks(case: dict[str, Any], text: str) -> None:
    assert text not in case["result"].output


@then("no .env file exists in the gflow home")
def no_home_env(case: dict[str, Any]) -> None:
    assert not case["home_env"].exists()


@then("the home .env is byte-identical to before")
def home_env_unchanged(case: dict[str, Any]) -> None:
    assert case["home_env"].read_bytes() == case["before"]


@then(parsers.parse('"{command}" no longer exits 11'))
def command_not_blocked(case: dict[str, Any], command: str) -> None:
    reset_settings()
    result = CliRunner().invoke(main, shlex.split(command)[1:])
    assert result.exit_code != 11, result.output
