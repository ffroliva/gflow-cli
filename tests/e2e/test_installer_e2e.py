"""Run the published bootstrap path against this tree's wheel in an empty home."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.e2e._redacted_env import RedactedEnv

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.e2e, pytest.mark.e2e_update]


@pytest.fixture(scope="module")
def wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if os.getenv("GFLOW_INSTALLER_E2E") != "1":
        pytest.skip("Set GFLOW_INSTALLER_E2E=1 for an isolated uv tool installation")
    out = tmp_path_factory.mktemp("wheel")
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out)], cwd=ROOT, check=True, timeout=180
    )
    (built,) = out.glob("gflow_cli-*.whl")
    return built


@pytest.mark.parametrize("shell", ["powershell", "pwsh"] if sys.platform == "win32" else ["bash"])
def test_installer_fresh_and_rerun_unattended(shell: str, tmp_path: Path, wheel: Path) -> None:
    uv = shutil.which("uv")
    assert uv
    home = tmp_path / "new user é漢"
    home.mkdir()
    # A local override exercises the unpinned production command without publishing a test release.
    override = tmp_path / "requirements.txt"
    override.write_text(f"gflow-cli @ {wheel.as_uri()}\n", encoding="utf-8")
    env = RedactedEnv(
        {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("GFLOW_CLI_", "UV_"))
            and k not in ("PYTHONPATH", "VIRTUAL_ENV", "PSModulePath")
        }
    )
    paths = [str(Path(uv).parent), *os.get_exec_path()]
    paths = [p for p in paths if p and not shutil.which("gflow", path=p)]
    # The host's uv and gflow often live in the same directory.
    if str(Path(uv).parent) not in paths:
        local = tmp_path / "tools"
        local.mkdir()
        shutil.copy2(uv, local)
        paths.insert(0, str(local))
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        APPDATA=str(home / "roaming"),
        LOCALAPPDATA=str(home / "local"),
        XDG_CONFIG_HOME=str(home / "config"),
        CODEX_HOME=str(home / "codex"),
        CLAUDE_CONFIG_DIR=str(home / "claude"),
        PATH=os.pathsep.join(paths),
        CI="1",
        GFLOW_CLI_HOME=str(home / "gflow"),
        GFLOW_CLI_TELEMETRY="0",
        GFLOW_CLI_UPDATE_CHECK="0",
        UV_TOOL_DIR=str(home / "tools"),
        UV_TOOL_BIN_DIR=str(home / "bin"),
        UV_OVERRIDE=str(override),
        UV_NO_CONFIG="1",
        UV_PYTHON=sys.executable,
        UV_CACHE_DIR=subprocess.check_output([uv, "cache", "dir"], text=True).strip(),
        PLAYWRIGHT_BROWSERS_PATH=str(home / "browsers"),
    )
    (tmp_path / ".env").write_text("GFLOW_CLI_BROWSER_VISIBILITY=invalid\n", encoding="ascii")
    args = (
        [shell, str(ROOT / "install.sh"), "--non-interactive"]
        if shell == "bash"
        else [shell, "-NoProfile", "-File", str(ROOT / "install.ps1"), "-NonInteractive"]
    )
    shim = home / "bin" / ("gflow.exe" if sys.platform == "win32" else "gflow")
    for _ in range(2):
        run = subprocess.run(
            args,
            cwd=tmp_path,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert run.returncode in (0, 33), run.stdout + run.stderr
        assert shim.is_file()
        help_text = subprocess.check_output(
            [str(shim), "setup", "--help"], cwd=home, env=env, text=True, timeout=60
        )
        assert "--non-interactive" in help_text
        assert not any((home / name).exists() for name in ("codex", "claude", "browsers"))
        assert not list((home / "gflow").glob("profile_*"))
