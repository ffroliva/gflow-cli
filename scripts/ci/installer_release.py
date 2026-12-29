"""Build stable release instructions from the exact uploaded installer bytes."""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path


def main(tag: str) -> None:
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise SystemExit("Expected a stable release tag")
    base = f"https://github.com/ffroliva/gflow-cli/releases/download/{tag}"
    hashes = {
        name: hashlib.sha256(Path(name).read_bytes()).hexdigest()
        for name in ("install.sh", "install.ps1")
    }
    Path("SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in hashes.items()), encoding="ascii"
    )
    unix = (
        '(d=$(mktemp -d) || exit 1; trap \'rm -f "$d/install.sh"; rmdir "$d"\' EXIT; '
        f'curl -fsSL --proto "=https" --max-time 60 {base}/install.sh > "$d/install.sh" && '
        f'echo "{hashes["install.sh"]}  $d/install.sh" | '
        "if command -v sha256sum >/dev/null; then sha256sum -c -; else shasum -a 256 -c -; fi && "
        'bash "$d/install.sh")'
    )
    windows = (
        "& { $ErrorActionPreference='Stop'; "
        "$p=Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString()+'.ps1'); "
        "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 60 "
        f"-Uri {base}/install.ps1 -OutFile $p; "
        f"if ((Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash -ne '{hashes['install.ps1']}') "
        "{ throw 'Installer checksum mismatch' }; & $p } "
        "finally { Remove-Item -LiteralPath $p -ErrorAction SilentlyContinue }; "
        "$a=[Environment]::GetCommandLineArgs(); "
        "if (($a -contains '-Command' -or $a -contains '-c') -and $a -notcontains '-NoExit') "
        "{ exit $LASTEXITCODE } }"
    )
    Path("INSTALL.md").write_text(
        f"# Guided installation ({tag})\n\n"
        "Review the installer assets before running. These commands verify the script, "
        "then install the current stable gflow-cli from PyPI using uv. "
        "Sign-in and assistant changes require consent.\n\n"
        f"## macOS and Linux (Bash, curl and sha256sum or shasum)\n\n```bash\n{unix}\n```\n\n"
        f"## Windows PowerShell\n\n```powershell\n{windows}\n```\n\n"
        "If scripts are restricted, use `uv tool install gflow-cli` and `gflow setup`. "
        "Exit 33 means installation succeeded with diagnostic findings.\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main(sys.argv[1])
