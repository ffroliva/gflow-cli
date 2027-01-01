from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="requires Windows cmd launchers")


def _escape_cmd_echo(text: str) -> str:
    """Escape cmd.exe metacharacters so `echo` prints the literal text."""
    for char in ("^", "&", "|", "<", ">"):
        text = text.replace(char, "^" + char)
    return text


@pytest.fixture(params=["powershell", "pwsh"])
def powershell(request: pytest.FixtureRequest) -> str:
    command = shutil.which(request.param)
    if command is None:
        pytest.skip(f"{request.param} is unavailable")
    return command


def _run_installer(
    tmp_path: Path,
    powershell: str,
    *,
    fail_install: bool = False,
    installed: bool = False,
    foreign_gflow: bool = False,
    setup_exit: int = 0,
    help_exit: int = 0,
    pinned_spec: str = "",
    extras: str = "",
    noisy: str = "",
    refused_flag: str = "",
) -> subprocess.CompletedProcess[str]:
    bindir = tmp_path / "tool bin"
    bindir.mkdir()
    calls = tmp_path / "calls.txt"
    uv = tmp_path / "uv.cmd"
    version = "0.123.0" if pinned_spec else "1.0.0"
    list_line = f"gflow-cli v{version}"
    if pinned_spec:
        list_line += f" [required: {pinned_spec}]"
        if extras:
            list_line += f" [extras: {extras}]"
    uv.write_text(
        "@echo off\r\n"
        'echo uv %*>>"%INSTALL_CALLS%"\r\n'
        + ("echo uv diagnostic 1>&2\r\n" if noisy == "uv" else "")
        + (f'echo %*|find "{refused_flag}" >nul && exit /b 2\r\n' if refused_flag else "")
        + 'if "%1 %2 %3"=="tool dir --bin" echo %UV_TOOL_BIN_DIR%\r\n'
        + (
            'if "%1 %2"=="tool list" if exist "%UV_TOOL_BIN_DIR%\\gflow.cmd" '
            f"echo {_escape_cmd_echo(list_line)}\r\n"
        )
        + ('if "%1 %2"=="tool install" exit /b 9\r\n' if fail_install else "")
        + 'if "%1 %2"=="tool install" copy "%~dp0stub.cmd" "%UV_TOOL_BIN_DIR%\\gflow.cmd" >nul\r\n'
        + "exit /b 0\r\n",
        encoding="utf-8",
    )
    gflow = bindir / "gflow.cmd" if installed else tmp_path / "stub.cmd"
    gflow.write_text(
        "@echo off\r\n"
        'echo gflow %*>>"%INSTALL_CALLS%"\r\n'
        + ("echo gflow diagnostic 1>&2\r\n" if noisy == "gflow" else "")
        + f'if "%1"=="--version" echo gflow {version}\r\n'
        # Like the real CLI, explain a refusal on stderr: Windows PowerShell 5.1 can throw on it.
        + ('if "%1 %2"=="setup --help" echo Error: refused 1>&2\r\n' if help_exit else "")
        + f'if "%1 %2"=="setup --help" exit /b {help_exit}\r\n'
        + f'if "%1"=="setup" exit /b {setup_exit}\r\n'
        "exit /b 0\r\n",
        encoding="utf-8",
    )
    if foreign_gflow:
        (tmp_path / "gflow.cmd").write_text("@echo off\r\nexit /b 0\r\n", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{tmp_path};{Path(os.environ['SystemRoot']) / 'System32'}",
        "UV_TOOL_BIN_DIR": str(bindir),
        "INSTALL_CALLS": str(calls),
        "PYTHONUTF8": "1",
        "UV_LINK_MODE": "copy",
    }
    env.pop("PSModulePath", None)
    script = Path(__file__).resolve().parents[1] / "install.ps1"
    invocation = ["-File", str(script), "-NonInteractive"]
    if setup_exit:
        env["INSTALL_SCRIPT"] = str(script)
        invocation = [
            "-Command",
            "$PSNativeCommandUseErrorActionPreference=$true; "
            "& $env:INSTALL_SCRIPT -NonInteractive; exit $LASTEXITCODE",
        ]
    if noisy:
        env["INSTALL_SCRIPT"] = str(script)
        # `2>$null` makes Windows PowerShell 5.1 throw on native stderr; a bare `2>&1` does not.
        invocation = [
            "-Command",
            "& $env:INSTALL_SCRIPT -NonInteractive 2>$null; exit $LASTEXITCODE",
        ]
    return subprocess.run(
        [powershell, "-NoProfile", *invocation],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_windows_installer_bootstraps_uv_and_runs_setup(powershell: str, tmp_path: Path) -> None:
    result = _run_installer(tmp_path, powershell)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines()
    assert "uv tool install gflow-cli" in calls
    assert "gflow setup --help" in calls
    assert "gflow setup --non-interactive" in calls


def test_windows_installer_maps_bootstrap_failure_to_11(powershell: str, tmp_path: Path) -> None:
    result = _run_installer(tmp_path, powershell, fail_install=True)
    assert result.returncode == 11
    assert "gflow-cli" in result.stdout + result.stderr


def test_windows_installer_keeps_existing_uv_tool_version(powershell: str, tmp_path: Path) -> None:
    result = _run_installer(tmp_path, powershell, installed=True)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines()
    assert "uv tool install gflow-cli" not in calls
    assert "gflow setup --non-interactive" in calls


def test_windows_installer_refuses_foreign_gflow(powershell: str, tmp_path: Path) -> None:
    result = _run_installer(tmp_path, powershell, foreign_gflow=True)
    assert result.returncode == 11
    calls = (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines()
    assert "uv tool install gflow-cli" not in calls
    assert not any(line.startswith("gflow ") for line in calls)


@pytest.mark.parametrize("code", [33, 130])
def test_setup_status_survives_native_errors(powershell: str, tmp_path: Path, code: int) -> None:
    assert _run_installer(tmp_path, powershell, setup_exit=code).returncode == code


def test_unattended_legacy_install_is_preserved(powershell: str, tmp_path: Path) -> None:
    result = _run_installer(tmp_path, powershell, installed=True, help_exit=2)
    assert result.returncode == 11
    assert "uv tool upgrade" in result.stderr
    assert "tool upgrade" not in (tmp_path / "calls.txt").read_text()


def test_bad_configuration_does_not_suggest_upgrade(powershell: str, tmp_path: Path) -> None:
    result = _run_installer(tmp_path, powershell, installed=True, help_exit=11)
    assert result.returncode == 11
    assert "gflow config" in result.stderr
    assert "upgrade" not in result.stderr


@pytest.mark.parametrize(
    ("extras", "expected_command"),
    [
        ("", "uv tool install gflow-cli@latest"),
        ("tts", 'uv tool install "gflow-cli[tts]@latest"'),
    ],
)
def test_pinned_uv_tool_gives_pin_and_reinstall_command(
    powershell: str, tmp_path: Path, extras: str, expected_command: str
) -> None:
    result = _run_installer(
        tmp_path,
        powershell,
        installed=True,
        help_exit=2,
        pinned_spec="==0.123.0",
        extras=extras,
    )
    assert result.returncode == 11
    combined = result.stdout + result.stderr
    assert "==0.123.0" in combined
    assert expected_command in combined
    calls = (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines()
    assert not any(line.startswith("uv tool upgrade") for line in calls)


@pytest.mark.parametrize("spec", [">=0.100", "<0.124", "==0.123.*", ">=0.100, <0.124"])
def test_range_constraint_keeps_the_upgrade_and_names_the_way_out(
    powershell: str, tmp_path: Path, spec: str
) -> None:
    result = _run_installer(
        tmp_path, powershell, installed=True, help_exit=2, pinned_spec=spec, extras="tts, pptx"
    )
    assert result.returncode == 11
    assert "Run uv tool upgrade gflow-cli" in result.stderr
    assert spec in result.stderr
    assert 'uv tool install "gflow-cli[tts,pptx]@latest"' in result.stderr


def test_older_uv_still_names_the_pin_and_asks_for_extras(powershell: str, tmp_path: Path) -> None:
    """Older uv reports the pin but refuses `--show-extras`."""
    result = _run_installer(
        tmp_path,
        powershell,
        installed=True,
        help_exit=2,
        pinned_spec="==0.123.0",
        refused_flag="--show-extras",
    )
    assert result.returncode == 11
    assert "pinned to ==0.123.0" in result.stderr
    assert "uv tool install gflow-cli@latest" in result.stderr
    # uv 0.5.10 cannot combine extras with `@latest`; `--upgrade` drops the pin there.
    assert 'uv tool install --upgrade "gflow-cli[tts]"' in result.stderr


def test_uv_without_either_list_flag_still_finds_the_tool(powershell: str, tmp_path: Path) -> None:
    result = _run_installer(
        tmp_path, powershell, installed=True, refused_flag="--show-version-specifiers"
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("noisy", ["uv", "gflow"])
@pytest.mark.parametrize("installed", [False, True])
def test_setup_status_survives_when_caller_redirects_error_output(
    powershell: str, tmp_path: Path, installed: bool, noisy: str
) -> None:
    result = _run_installer(tmp_path, powershell, installed=installed, noisy=noisy, setup_exit=33)
    assert result.returncode == 33, result.stdout + result.stderr
    calls = (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines()
    assert "gflow setup --non-interactive" in calls
