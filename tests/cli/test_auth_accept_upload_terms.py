"""`gflow auth accept-upload-terms`: the account owner's acceptance, from a terminal (#1496).

The use case is replaced by a recorder; its own behaviour is covered by
tests/auth/test_upload_terms.py. The TTY checks are the module's injectable helpers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli import cli_auth_upload_terms as cmd
from gflow_cli.cli import main
from gflow_cli.config import get_settings


def _make_profile(name: str) -> Path:
    pdir = get_settings().profile_subdir(name)
    pdir.mkdir(parents=True, exist_ok=True)
    return pdir


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, str]]:
    seen: list[tuple[Path, str]] = []

    async def accept(profile_dir: Path, *, profile: str) -> bool:
        seen.append((profile_dir, profile))
        return True

    monkeypatch.setattr(cmd, "accept_video_upload_terms", accept)
    monkeypatch.setattr(cmd, "_stdin_is_a_terminal", lambda: True)
    monkeypatch.setattr(cmd, "_stdout_is_a_terminal", lambda: True)
    return seen


def _run(*args: str, input: str | None = None) -> Any:  # noqa: A002 - CliRunner's name
    return CliRunner().invoke(main, ["auth", "accept-upload-terms", *args], input=input)


@pytest.mark.parametrize("stream", ["_stdin_is_a_terminal", "_stdout_is_a_terminal"])
def test_without_a_terminal_it_refuses_before_anything_opens(
    monkeypatch: pytest.MonkeyPatch, calls: list[Any], stream: str
) -> None:
    """Scenario 5: an agent's shell, CI or a pipe is refused; nothing is written."""
    _make_profile("probe")
    monkeypatch.setattr(cmd, stream, lambda: False)
    result = _run("--profile", "probe", input="probe\n")
    assert result.exit_code == 2
    assert "account owner must run this in a terminal" in result.output
    assert calls == []


@pytest.mark.parametrize("name", ["../x", "a/b", "a\\b", ".."])
def test_an_unsafe_profile_name_is_refused_before_the_prompt(calls: list[Any], name: str) -> None:
    """Scenario 7."""
    result = _run("--profile", name, input=f"{name}\n")
    assert result.exit_code == 2
    assert "Type the profile name" not in result.output
    assert calls == []


def test_a_missing_profile_is_refused_before_the_prompt(calls: list[Any]) -> None:
    """Scenario 7: the shared missing-profile check, exit 2."""
    result = _run("--profile", "nobody", input="nobody\n")
    assert result.exit_code == 2
    assert "Type the profile name" not in result.output
    assert calls == []


def test_a_wrong_confirmation_records_nothing(calls: list[Any]) -> None:
    """Scenario 6."""
    _make_profile("probe")
    result = _run("--profile", "probe", input="yes\n")
    assert result.exit_code == 2
    assert calls == []


def test_the_typed_profile_name_records_the_acceptance(calls: list[Any]) -> None:
    pdir = _make_profile("probe")
    result = _run("--profile", "probe", input="probe\n")
    assert result.exit_code == 0, result.output
    assert calls == [(pdir, "probe")]
    assert "recorded" in result.output.splitlines()[-1]
    # The statement the owner affirms, before the prompt.
    statement = result.output.split("Type the profile name")[0]
    for phrase in (
        "hold the rights to every video",
        "every later upload",
        "gflow serve",
        "gflow mcp run",
        "not to the Google account",
        "no command to undo",
        "flow-video-upload-consent-dismissed",
    ):
        assert phrase in statement, phrase


def test_an_existing_acceptance_says_so(monkeypatch: pytest.MonkeyPatch, calls: list[Any]) -> None:
    """Scenario 13."""

    async def already(_profile_dir: Path, *, profile: str) -> bool:  # noqa: ARG001
        return False

    monkeypatch.setattr(cmd, "accept_video_upload_terms", already)
    _make_profile("probe")
    result = _run("--profile", "probe", input="probe\n")
    assert result.exit_code == 0
    assert "already recorded" in result.output.splitlines()[-1]


def test_the_terminal_helpers_read_the_real_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import sys

    monkeypatch.setattr(sys, "stdin", io.StringIO())
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    assert cmd._stdin_is_a_terminal() is False  # pyright: ignore[reportPrivateUsage]
    assert cmd._stdout_is_a_terminal() is False  # pyright: ignore[reportPrivateUsage]
