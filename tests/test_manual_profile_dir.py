"""Focused offline tests for manual `--profile-dir` / `GFLOW_CLI_PROFILE_DIR` override."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli import auth, profile_store
from gflow_cli.auth import cookies, real_chrome, verification
from gflow_cli.cli import main
from gflow_cli.config import Settings, get_settings, reset_settings
from gflow_cli.errors import SecurityError


def test_settings_profile_dir_overrides_profile_subdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "gflow_home"
    ext_profile = tmp_path / "shared_chrome_profile"
    ext_profile.mkdir(parents=True)

    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_PROFILE_DIR", str(ext_profile))
    reset_settings()

    settings = get_settings()
    assert settings.profile_dir == ext_profile
    assert settings.profile_subdir("default") == ext_profile
    assert auth.profile_dir("default") == ext_profile
    # Empty GFLOW_CLI_HOME has no profile_* folders, yet resolve_profile succeeds:
    assert profile_store.resolve_profile(None) == "shared_chrome_profile"


def test_empty_profile_dir_env_means_unset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "gflow_home"
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_PROFILE_DIR", "   ")
    reset_settings()

    settings = get_settings()
    assert settings.profile_dir is None
    assert settings.profile_subdir("work") == home / "profile_work"


def test_boundary_checks_allow_explicit_profile_dir_and_reject_other_outside_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "gflow_home"
    home.mkdir()
    allowed_external = tmp_path / "allowed_external"
    allowed_external.mkdir()
    rogue_external = tmp_path / "rogue_external"
    rogue_external.mkdir()

    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_PROFILE_DIR", str(allowed_external))
    reset_settings()

    settings = Settings(_env_file=())
    assert settings.is_allowed_profile_dir(allowed_external, strict=True) is True
    assert settings.is_allowed_profile_dir(rogue_external, strict=True) is False

    # Allowed external profile passes boundary checks:
    cookies.require_in_home(allowed_external)
    verification._validate_profile_in_home(allowed_external)  # noqa: SLF001
    real_chrome._validate_profile_dir(allowed_external, settings)  # noqa: SLF001

    # Unconfigured external directory is still blocked with SecurityError:
    with pytest.raises(SecurityError):
        cookies.require_in_home(rogue_external)
    with pytest.raises(SecurityError):
        verification._validate_profile_in_home(rogue_external)  # noqa: SLF001
    with pytest.raises(SecurityError):
        real_chrome._validate_profile_dir(rogue_external, settings)  # noqa: SLF001


def test_cli_root_profile_dir_flag_exposes_option_and_sets_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ext_profile = tmp_path / "cli_flag_profile"
    ext_profile.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GFLOW_CLI_PROFILE_DIR", raising=False)
    reset_settings()

    runner = CliRunner()
    help_res = runner.invoke(main, ["--help"])
    assert help_res.exit_code == 0
    assert "--profile-dir" in help_res.output

    cfg_res = runner.invoke(
        main,
        ["--profile-dir", str(ext_profile), "config", "get", "GFLOW_CLI_PROFILE_DIR", "--json"],
    )
    assert cfg_res.exit_code == 0
    assert str(ext_profile) in cfg_res.output
