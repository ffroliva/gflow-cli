"""CLI tests for `gflow auth open` (#1788)."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from click.testing import CliRunner

from gflow_cli.auth import OpenProfileResult
from gflow_cli.cli import main
from gflow_cli.config import get_settings
from gflow_cli.errors import (
    AuthMissingError,
    BrowserSandboxUnavailableError,
    ConfigurationError,
    ProfileLockedError,
)

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _interactive_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """CliRunner is not a terminal; `auth open` refuses such a caller (#2005)."""
    monkeypatch.setattr("gflow_cli.cli_auth_upload_terms._stdin_is_a_terminal", lambda: True)
    monkeypatch.setattr("gflow_cli.cli_auth_upload_terms._stdout_is_a_terminal", lambda: True)


@pytest.mark.parametrize("stream", ["stdin", "stdout"])
def test_auth_open_refuses_a_non_interactive_caller(
    monkeypatch: pytest.MonkeyPatch, stream: str
) -> None:
    monkeypatch.setattr(f"gflow_cli.cli_auth_upload_terms._{stream}_is_a_terminal", lambda: False)
    mock_open = AsyncMock()
    monkeypatch.setattr("gflow_cli.auth.open_browser", mock_open)

    result = CliRunner().invoke(main, ["auth", "open", "--profile", "ghost"])

    assert result.exit_code == 2, result.output
    assert "a person must run this in a terminal" in result.output
    mock_open.assert_not_awaited()
    assert not get_settings().profile_subdir("ghost").exists()


def _make_profile(name: str) -> Path:
    pdir = get_settings().profile_subdir(name)
    pdir.mkdir(parents=True, exist_ok=True)
    return pdir


def test_auth_open_uses_resolved_default_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    pdir = _make_profile("default")
    mock_open = AsyncMock(return_value=OpenProfileResult(profile_dir=pdir, clean_teardown=True))
    monkeypatch.setattr("gflow_cli.auth.open_browser", mock_open)

    result = CliRunner().invoke(main, ["auth", "open"])

    assert result.exit_code == 0, result.output
    mock_open.assert_awaited_once_with("default", browser="auto", url=None)
    assert "Browser closed." in result.output
    assert "profile_default" in result.output.replace("\n", "")  # the console wraps long paths


def test_auth_open_forwards_profile_browser_and_url(monkeypatch: pytest.MonkeyPatch) -> None:
    pdir = _make_profile("work")
    mock_open = AsyncMock(return_value=OpenProfileResult(profile_dir=pdir, clean_teardown=True))
    monkeypatch.setattr("gflow_cli.auth.open_browser", mock_open)

    result = CliRunner().invoke(
        main,
        [
            "auth",
            "open",
            "--profile",
            "work",
            "--browser",
            "internal",
            "--url",
            "https://flow.google.com/project/abc",
        ],
    )

    assert result.exit_code == 0, result.output
    mock_open.assert_awaited_once_with(
        "work",
        browser="internal",
        url="https://flow.google.com/project/abc",
    )


def test_auth_open_warns_when_teardown_is_incomplete(monkeypatch: pytest.MonkeyPatch) -> None:
    pdir = _make_profile("default")
    monkeypatch.setattr(
        "gflow_cli.auth.open_browser",
        AsyncMock(return_value=OpenProfileResult(profile_dir=pdir, clean_teardown=False)),
    )

    result = CliRunner().invoke(main, ["auth", "open"])

    assert result.exit_code == 0, result.output
    assert "may still hold" in result.output
    assert "Browser closed." not in result.output


def test_auth_open_without_profiles_exits_2() -> None:
    result = CliRunner().invoke(main, ["auth", "open"])

    assert result.exit_code == 2
    assert "No profiles found" in result.output


def test_auth_open_surfaces_profile_locked_error_and_escapes_brackets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_profile("p[chain]")
    err = ProfileLockedError(
        detail="profile_p[chain] is locked",
        remediation_hint="Close the window holding profile_p[chain] and retry.",
    )
    monkeypatch.setattr("gflow_cli.auth.open_browser", AsyncMock(side_effect=err))
    monkeypatch.setenv("COLUMNS", "300")

    result = CliRunner().invoke(main, ["auth", "open", "--profile", "p[chain]"])

    assert result.exit_code == 11
    assert "profile_p[chain]" in result.output
    assert "Close the window holding profile_p[chain]" in result.output


def test_auth_open_surfaces_browser_sandbox_remediation(monkeypatch: pytest.MonkeyPatch) -> None:
    _make_profile("default")
    monkeypatch.setattr(
        "gflow_cli.auth.open_browser",
        AsyncMock(
            side_effect=BrowserSandboxUnavailableError(
                detail="Chromium reported that it cannot start its sandbox."
            )
        ),
    )
    result = CliRunner().invoke(main, ["auth", "open"])
    assert result.exit_code == 11
    assert "AppArmor profile" in result.output
    assert "kernel.apparmor_restrict_unprivileged_userns=0" in result.output


def test_auth_open_surfaces_auth_missing_and_invalid_url_exit_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "gflow_cli.auth.open_browser",
        AsyncMock(side_effect=AuthMissingError("missing", remediation_hint="run login")),
    )
    res_missing = CliRunner().invoke(main, ["auth", "open", "--profile", "ghost"])
    assert res_missing.exit_code == 8
    assert "run login" in res_missing.output

    monkeypatch.setattr(
        "gflow_cli.auth.open_browser",
        AsyncMock(side_effect=ConfigurationError(detail="Invalid --url")),
    )
    res_cfg = CliRunner().invoke(main, ["auth", "open", "--profile", "ghost", "--url", "http://x"])
    assert res_cfg.exit_code == 11


def test_auth_open_keyboard_interrupt_exits_130(monkeypatch: pytest.MonkeyPatch) -> None:
    _make_profile("default")
    monkeypatch.setattr("gflow_cli.auth.open_browser", AsyncMock(side_effect=KeyboardInterrupt))

    result = CliRunner().invoke(main, ["auth", "open"])

    assert result.exit_code == 130
    assert "profile lock released" in result.output


def test_auth_open_unexpected_launch_error_prints_one_line_and_exits_1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _make_profile("default")
    monkeypatch.setattr(
        "gflow_cli.auth.open_browser",
        AsyncMock(
            side_effect=RuntimeError(
                "Missing X server or $DISPLAY (https://user:s3cret@flow.google.com/)"
            )
        ),
    )

    result = CliRunner().invoke(main, ["auth", "open"])

    assert result.exit_code == 1
    assert "Unexpected error opening browser:" in result.output
    assert "Missing X server or $DISPLAY" in result.output
    assert "s3cret" not in result.output
    assert "Traceback" not in result.output
