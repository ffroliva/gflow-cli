"""Check versioned installer commands on the same shells users run."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/installer_release.py"


@pytest.mark.parametrize(("suffix", "flag"), [("sh", "-c"), ("ps1", "-Command"), ("ps1", "-c")])
@pytest.mark.parametrize("tamper", [False, True])
def test_release_command(
    tmp_path: Path, suffix: str, flag: str, tamper: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    for ext, body in (
        ("sh", "read -r answer; echo ran-$answer; exit 33"),
        ("ps1", "$answer = Read-Host; Write-Output ran-$answer; exit 33"),
    ):
        (tmp_path / f"install.{ext}").write_bytes(body.encode())
    subprocess.run([sys.executable, str(SCRIPT), "v1.2.3"], cwd=tmp_path, check=True)
    asset = tmp_path / f"install.{suffix}"
    digest = hashlib.sha256(asset.read_bytes()).hexdigest()
    assert f"{digest}  {asset.name}" in (tmp_path / "SHA256SUMS").read_text()
    notes = (tmp_path / "INSTALL.md").read_text()
    (command,) = [line for line in notes.splitlines() if f"/v1.2.3/{asset.name}" in line]
    assert digest in command
    if tamper:
        asset.write_bytes(b"echo ran-bad")
    if suffix == "sh":
        bash = shutil.which("bash")
        if not bash:
            pytest.skip("Unix Bash")
        args = [
            bash,
            "-c",
            "curl() { cat install.sh; }; "
            "if command -v sha256sum >/dev/null; then shasum() { return 127; }; fi; " + command,
        ]
    else:
        monkeypatch.delenv("PSModulePath", raising=False)
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            pytest.skip("PowerShell unavailable")
        args = [
            shell,
            "-NoProfile",
            flag,
            "function Invoke-WebRequest { param($Uri, $OutFile, [switch]$UseBasicParsing, "
            "$TimeoutSec) "
            "Copy-Item install.ps1 $OutFile }; " + command,
        ]
    proc = subprocess.run(
        args, cwd=tmp_path, text=True, input="ok\n", capture_output=True, timeout=30
    )
    if tamper:
        assert proc.returncode != 0
        assert "ran-" not in proc.stdout
    else:
        assert proc.returncode == 33, proc
        assert "ran-ok" in proc.stdout
