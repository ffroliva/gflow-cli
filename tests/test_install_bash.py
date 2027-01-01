"""Behavioral tests for POSIX ``install.sh`` running under real Bash.

Exercises the bootstrap script end-to-end with isolated fake ``uv``, ``gflow``,
``curl``, ``uname``, and ``ldd`` executables in ``tmp_path`` — zero network,
zero real user configs, zero browser launches.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO_ROOT / "install.sh"

# Official astral-sh/uv 0.14.0 release archive SHA-256 digests
# (from `gh api repos/astral-sh/uv/releases/tags/0.14.0`).
UV_0_14_0_DIGESTS: dict[str, str] = {
    "uv-aarch64-apple-darwin.tar.gz": (
        "9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1"
    ),
    "uv-x86_64-apple-darwin.tar.gz": (
        "07fdb9ee2c47f75a690aa112499a47795d16f4d4c6003e1fb039d129a7f75f45"
    ),
    "uv-x86_64-unknown-linux-gnu.tar.gz": (
        "5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9"
    ),
    "uv-x86_64-unknown-linux-musl.tar.gz": (
        "faea6f7a44be208b108a0356a889cad02491e558920276c8622cf8c9d2caca08"
    ),
    "uv-aarch64-unknown-linux-gnu.tar.gz": (
        "8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef"
    ),
    "uv-aarch64-unknown-linux-musl.tar.gz": (
        "b2e6fd5c9810c7a510850c23d53b673c46c38cbdf88c20c20a4e2f2fcc6c699c"
    ),
}


def _find_bash() -> str:
    """Locate a real POSIX Bash executable (preferring Git Bash on Windows)."""
    if sys.platform == "win32":
        candidates = [
            Path(r"C:\Program Files\Git\usr\bin\bash.exe"),
            Path(r"C:\Program Files\Git\bin\bash.exe"),
        ]
        for cand in candidates:
            if cand.is_file():
                return str(cand)
        found = shutil.which("bash")
        if found and "system32" not in found.lower() and "windowsapps" not in found.lower():
            return found
        pytest.skip("Git Bash not found on Windows")
    found = shutil.which("bash")
    if not found:
        pytest.skip("bash not found")
    return found


def _to_posix(path: Path) -> str:
    """Convert a local filesystem path into the POSIX path Bash expects."""
    raw = str(path)
    if sys.platform != "win32":
        return raw
    # Convert C:\foo\bar -> /c/foo/bar for MSYS2 / Git Bash.
    normalized = raw.replace("\\", "/")
    if len(normalized) >= 2 and normalized[1] == ":":
        return f"/{normalized[0].lower()}{normalized[2:]}"
    return normalized


def _system_posix_path() -> str:
    """Minimal safe system PATH providing coreutils/tar/awk/tr inside Bash."""
    if sys.platform == "win32":
        return "/usr/bin:/bin:/mingw64/bin"
    return "/usr/bin:/bin"


def _write_exec(path: Path, body: str) -> Path:
    """Write an LF-terminated executable Bash script."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body.replace("\r\n", "\n"), encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _make_fake_gflow_script(
    log_file: Path,
    *,
    has_setup: bool = True,
    version_rc: int = 0,
    setup_rc: int = 0,
) -> str:
    """Return a fake ``gflow`` script body that records invocations and env."""
    log_posix = _to_posix(log_file)
    setup_help_rc = 0 if has_setup else 2
    return (
        "#!/usr/bin/env bash\n"
        f'printf "ARGS:%s\\nPWD:%s\\nPATH:%s\\n" "$*" "$PWD" "$PATH" >> "{log_posix}"\n'
        'if [ "${1:-}" = "--version" ]; then\n'
        f"  [ {version_rc} -eq 0 ] && echo 'gflow 0.124.0'\n"
        f"  exit {version_rc}\n"
        "fi\n"
        'if [ "${1:-}" = "setup" ] && [ "${2:-}" = "--help" ]; then\n'
        f"  [ {setup_help_rc} -eq 0 ] && echo 'Usage: gflow setup [--non-interactive]'\n"
        f"  exit {setup_help_rc}\n"
        "fi\n"
        'if [ "${1:-}" = "setup" ]; then\n'
        '  echo "setup-ran:$*"\n'
        f"  exit {setup_rc}\n"
        "fi\n"
        "exit 0\n"
    )


def _make_fake_uv(
    uv_path: Path,
    tool_bin: Path,
    uv_log: Path,
    gflow_log: Path,
    *,
    installed: bool = False,
    install_rc: int = 0,
    upgrade_rc: int = 0,
    gflow_has_setup: bool = True,
    gflow_version_rc: int = 0,
    gflow_setup_rc: int = 0,
    create_launcher_on_install: bool = True,
    upgrade_enables_setup: bool = True,
    required_spec: str = "",
    extras: str = "",
) -> Path:
    """Create a stateful fake ``uv`` executable backed by a marker file."""
    state_dir = uv_path.parent / ".uv_state"
    state_dir.mkdir(parents=True, exist_ok=True)
    installed_marker = state_dir / "installed"
    upgraded_marker = state_dir / "upgraded"
    if installed:
        installed_marker.write_text("0.124.0\n", encoding="utf-8")

    gflow_after_install = state_dir / "gflow_installed.sh"
    _write_exec(
        gflow_after_install,
        _make_fake_gflow_script(
            gflow_log,
            has_setup=gflow_has_setup,
            version_rc=gflow_version_rc,
            setup_rc=gflow_setup_rc,
        ),
    )
    gflow_after_upgrade = state_dir / "gflow_upgraded.sh"
    _write_exec(
        gflow_after_upgrade,
        _make_fake_gflow_script(
            gflow_log,
            has_setup=upgrade_enables_setup,
            version_rc=0,
            setup_rc=gflow_setup_rc,
        ),
    )

    body = f"""#!/usr/bin/env bash
set -euo pipefail
printf "UV:%s\\n" "$*" >> "{_to_posix(uv_log)}"
if [ "${{1:-}}" = "tool" ] && [ "${{2:-}}" = "dir" ] && [ "${{3:-}}" = "--bin" ]; then
  printf '%s\\n' "{_to_posix(tool_bin)}"
  exit 0
fi
if [ "${{1:-}}" = "tool" ] && [ "${{2:-}}" = "list" ]; then
  if [ -f "{_to_posix(installed_marker)}" ]; then
    ver="$(cat "{_to_posix(installed_marker)}")"
    line="gflow-cli v$ver"
    case " $* " in
      *" --show-version-specifiers "*)
        if [ -n "{required_spec}" ]; then line="$line [required: {required_spec}]"; fi ;;
    esac
    case " $* " in
      *" --show-extras "*)
        if [ -n "{extras}" ]; then line="$line [extras: {extras}]"; fi ;;
    esac
    printf '%s\\n- gflow\\n' "$line"
  else
    printf 'No tools installed\\n'
  fi
  exit 0
fi
if [ "${{1:-}}" = "tool" ] && [ "${{2:-}}" = "install" ]; then
  [ {install_rc} -ne 0 ] && exit {install_rc}
  printf '0.124.0\\n' > "{_to_posix(installed_marker)}"
  if [ {1 if create_launcher_on_install else 0} -eq 1 ]; then
    mkdir -p "{_to_posix(tool_bin)}"
    cp "{_to_posix(gflow_after_install)}" "{_to_posix(tool_bin / "gflow")}"
    chmod +x "{_to_posix(tool_bin / "gflow")}"
  fi
  exit 0
fi
if [ "${{1:-}}" = "tool" ] && [ "${{2:-}}" = "upgrade" ]; then
  [ {upgrade_rc} -ne 0 ] && exit {upgrade_rc}
  printf '0.124.0\\n' > "{_to_posix(installed_marker)}"
  touch "{_to_posix(upgraded_marker)}"
  mkdir -p "{_to_posix(tool_bin)}"
  cp "{_to_posix(gflow_after_upgrade)}" "{_to_posix(tool_bin / "gflow")}"
  chmod +x "{_to_posix(tool_bin / "gflow")}"
  exit 0
fi
exit 1
"""
    return _write_exec(uv_path, body)


def _run_installer(
    tmp_path: Path,
    args: list[str],
    *,
    path_prefix: list[Path] | None = None,
    raw_path_prefix: list[str] | None = None,
    home: Path | None = None,
    cwd: Path | None = None,
    extra_env: dict[str, str] | None = None,
    stdin_text: str | None = None,
    include_system_path: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run ``install.sh`` in an isolated environment."""
    bash = _find_bash()
    home_dir = home or (tmp_path / "home")
    home_dir.mkdir(parents=True, exist_ok=True)
    work_cwd = cwd or (tmp_path / "caller_cwd")
    work_cwd.mkdir(parents=True, exist_ok=True)
    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    path_parts: list[str] = []
    if raw_path_prefix:
        path_parts.extend(raw_path_prefix)
    if path_prefix:
        path_parts.extend(_to_posix(p) for p in path_prefix)
    if include_system_path:
        path_parts.append(_system_posix_path())

    env: dict[str, str] = {
        "HOME": _to_posix(home_dir),
        "TMPDIR": _to_posix(tmp_dir),
        "PATH": ":".join(path_parts),
        "LC_ALL": "C",
    }
    if sys.platform == "win32":
        for key in ("SYSTEMROOT", "WINDIR", "COMSPEC"):
            if key in os.environ:
                env[key] = os.environ[key]
    if extra_env:
        env.update(extra_env)

    return subprocess.run(
        [bash, _to_posix(INSTALL_SH), *args],
        cwd=work_cwd,
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


def _make_fake_uname(bin_dir: Path, os_name: str, arch: str) -> None:
    _write_exec(
        bin_dir / "uname",
        f"""#!/usr/bin/env bash
case "${{1:-}}" in
  -s) printf '%s\\n' "{os_name}" ;;
  -m) printf '%s\\n' "{arch}" ;;
  *) printf '%s\\n' "{os_name}" ;;
esac
""",
    )


def _make_fake_ldd(bin_dir: Path, output: str) -> None:
    _write_exec(
        bin_dir / "ldd",
        f"""#!/usr/bin/env bash
printf '%s\\n' "{output}"
""",
    )


def _make_uv_tarball(dest: Path, stem: str, uv_script_path: Path) -> Path:
    """Create a real gzipped tar archive matching Astral's uv tarball layout."""
    with tarfile.open(dest, "w:gz") as tf:
        info = tarfile.TarInfo(name=f"{stem}/uv")
        data = uv_script_path.read_bytes()
        info.size = len(data)
        info.mode = 0o755
        with uv_script_path.open("rb") as source:
            tf.addfile(info, source)
            source.seek(0)
            info.name = f"{stem}/uvx"
            tf.addfile(info, source)
    return dest


def test_install_sh_exists_lf_bash32() -> None:
    """Script exists, uses LF, passes ``bash -n`` and avoids Bash 4+isms."""
    assert INSTALL_SH.is_file(), f"Missing {INSTALL_SH}"
    raw = INSTALL_SH.read_bytes()
    assert b"\r\n" not in raw, "install.sh must use LF line endings"
    text = raw.decode("utf-8")

    # Bash 3.2 compatibility + contract invariants.
    for forbidden in ("declare -A", "mapfile", "readarray", "local -n", "|&", "/dev/tty"):
        assert forbidden not in text, f"Forbidden construct in install.sh: {forbidden}"
    assert not re.search(r"\$\{[A-Za-z_][A-Za-z0-9_]*(\^\^|,,)", text), "Bash 4 case mod used"
    assert not re.search(r"\bsudo\b", text), "install.sh must never invoke sudo"
    assert "playwright" not in text.lower(), "install.sh must not download bundled Chromium"

    for asset, digest in UV_0_14_0_DIGESTS.items():
        assert asset in text, f"Missing pinned uv 0.14.0 asset: {asset}"
        assert digest in text, f"Missing pinned SHA-256 digest for {asset}"

    syntax = subprocess.run(
        [_find_bash(), "-n", _to_posix(INSTALL_SH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert syntax.returncode == 0, f"bash -n failed:\n{syntax.stderr}"


def test_fresh_install_existing_uv_no_pin_safe_child_path_and_path_guidance(
    tmp_path: Path,
) -> None:
    """Fresh install runs ``uv tool install gflow-cli`` (no pin), checks setup, hands off."""
    fake_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    home = tmp_path / "home"
    _make_fake_uv(fake_bin / "uv", tool_bin, uv_log, gflow_log, installed=False)

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        path_prefix=[fake_bin],
        home=home,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"

    uv_calls = uv_log.read_text(encoding="utf-8").splitlines()
    assert "UV:tool install gflow-cli" in uv_calls

    gflow_text = gflow_log.read_text(encoding="utf-8")
    assert "ARGS:setup --help" in gflow_text
    assert "ARGS:setup --non-interactive" in gflow_text
    # Tool bin and uv bin are prepended to child PATH.
    path_lines = [ln[5:] for ln in gflow_text.splitlines() if ln.startswith("PATH:")]
    assert path_lines
    assert path_lines[-1].startswith(f"{_to_posix(tool_bin)}:")
    assert _to_posix(fake_bin) in path_lines[-1].split(":")

    # PATH repair guidance mentions current and next terminal; no shell profiles edited.
    combined = res.stdout + res.stderr
    assert _to_posix(tool_bin) in combined
    assert "export PATH=" in combined
    for rc_file in (".bashrc", ".zshrc", ".profile", ".bash_profile"):
        assert not (home / rc_file).exists()


def test_caller_cwd_decoys_and_relative_path_entries_are_ignored(tmp_path: Path) -> None:
    """Decoy ``.env``, ``./uv``, ``./gflow``, and relative PATH entries are ignored."""
    fake_bin = tmp_path / "real_uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    decoy_hit = tmp_path / "decoy_hit"
    caller_cwd = tmp_path / "caller_cwd"
    caller_cwd.mkdir(parents=True, exist_ok=True)
    (caller_cwd / ".env").write_text("GFLOW_CLI_PROFILE=poisoned\n", encoding="utf-8")
    _write_exec(
        caller_cwd / "uv",
        f'#!/usr/bin/env bash\necho uv-decoy > "{_to_posix(decoy_hit)}"\nexit 99\n',
    )
    _write_exec(
        caller_cwd / "gflow",
        f'#!/usr/bin/env bash\necho gflow-decoy > "{_to_posix(decoy_hit)}"\nexit 99\n',
    )
    _make_fake_uv(fake_bin / "uv", tool_bin, uv_log, gflow_log, installed=False)

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        raw_path_prefix=["", ".", "./sub"],
        path_prefix=[fake_bin],
        cwd=caller_cwd,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert not decoy_hit.exists(), "Decoy executable in caller cwd was executed!"

    gflow_lines = gflow_log.read_text(encoding="utf-8").splitlines()
    pwd_lines = [ln[4:] for ln in gflow_lines if ln.startswith("PWD:")]
    assert pwd_lines and pwd_lines[-1] != _to_posix(caller_cwd)
    # Temp work dir must be cleaned up on exit.
    assert not Path(pwd_lines[-1]).exists()
    # Child PATH contains no relative or empty segments.
    path_lines = [ln[5:] for ln in gflow_lines if ln.startswith("PATH:")]
    for seg in path_lines[-1].split(":"):
        assert seg.startswith("/"), f"Non-absolute segment leaked into child PATH: {seg!r}"


def test_spaces_and_unicode_in_home_cwd_and_tool_bin(tmp_path: Path) -> None:
    """Paths containing spaces and Unicode characters work cleanly."""
    home = tmp_path / "home café user"
    cwd = tmp_path / "work dir résumé"
    fake_bin = tmp_path / "uv bin 日本"
    tool_bin = tmp_path / "tool bin naïve"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    _make_fake_uv(fake_bin / "uv", tool_bin, uv_log, gflow_log, installed=False)

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        path_prefix=[fake_bin],
        home=home,
        cwd=cwd,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert "ARGS:setup --non-interactive" in gflow_log.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("os_name", "arch", "ldd_out", "expected_asset"),
    [
        ("Linux", "x86_64", "ldd (GNU libc) 2.39", "uv-x86_64-unknown-linux-gnu.tar.gz"),
        ("Linux", "x86_64", "musl libc (x86_64)", "uv-x86_64-unknown-linux-musl.tar.gz"),
        ("Linux", "aarch64", "ldd (GNU libc) 2.39", "uv-aarch64-unknown-linux-gnu.tar.gz"),
        ("Linux", "aarch64", "musl libc (aarch64)", "uv-aarch64-unknown-linux-musl.tar.gz"),
        ("Darwin", "arm64", "", "uv-aarch64-apple-darwin.tar.gz"),
        ("Darwin", "x86_64", "", "uv-x86_64-apple-darwin.tar.gz"),
    ],
)
def test_bootstrap_uv_archive_selects_pinned_asset_and_installs(
    tmp_path: Path,
    os_name: str,
    arch: str,
    ldd_out: str,
    expected_asset: str,
) -> None:
    """Absent ``uv`` downloads the pinned 0.14.0 archive for OS/arch, verifies, installs."""
    shims = tmp_path / "shims"
    tool_bin = tmp_path / "tool_bin"
    home = tmp_path / "home"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    curl_log = tmp_path / "curl.log"

    _make_fake_uname(shims, os_name, arch)
    if os_name == "Linux":
        _make_fake_ldd(shims, ldd_out)

    # Build a valid tar.gz containing our fake uv binary.
    staged_uv = tmp_path / "staged_uv"
    _make_fake_uv(staged_uv, tool_bin, uv_log, gflow_log, installed=False)
    stem = expected_asset.removesuffix(".tar.gz")
    tarball = _make_uv_tarball(tmp_path / expected_asset, stem, staged_uv)
    existing = home / ".local/bin/uvx"
    existing.parent.mkdir(parents=True)
    existing.write_text("keep")

    # Fake curl records args/URL and copies our prepared tarball to `-o <path>`.
    _write_exec(
        shims / "curl",
        f"""#!/usr/bin/env bash
set -euo pipefail
printf 'CURL:%s\\n' "$*" >> "{_to_posix(curl_log)}"
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
cp "{_to_posix(tarball)}" "$out"
""",
    )
    # Stub verifier to return the exact pinned digest for the downloaded archive.
    expected_digest = UV_0_14_0_DIGESTS[expected_asset]
    _write_exec(
        shims / "sha256sum",
        f"""#!/usr/bin/env bash
[ -s "$1" ] || exit 1
printf '%s  %s\\n' "{expected_digest}" "$1"
""",
    )

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        path_prefix=[shims],
        home=home,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"

    curl_call = curl_log.read_text(encoding="utf-8")
    assert existing.read_text() == "keep"
    expected_url = f"https://github.com/astral-sh/uv/releases/download/0.14.0/{expected_asset}"
    assert expected_url in curl_call
    assert "--proto =https" in curl_call or "--proto '=https'" in curl_call
    assert "--tlsv1.2" in curl_call
    assert (home / ".local" / "bin" / "uv").is_file()
    assert "UV:tool install gflow-cli" in uv_log.read_text(encoding="utf-8")
    assert "ARGS:setup --non-interactive" in gflow_log.read_text(encoding="utf-8")


def test_tampered_uv_archive_fails_closed_with_real_sha256sum(tmp_path: Path) -> None:
    """Real ``sha256sum`` rejects a tampered archive with exit 11 and never installs uv."""
    shims = tmp_path / "shims"
    home = tmp_path / "home"
    _make_fake_uname(shims, "Linux", "x86_64")
    _make_fake_ldd(shims, "ldd (GNU libc) 2.39")
    _write_exec(
        shims / "curl",
        """#!/usr/bin/env bash
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
printf 'tampered-bytes' > "$out"
""",
    )

    res = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[shims], home=home)
    assert res.returncode == 11, f"Expected 11, got {res.returncode}: {res.stdout}\n{res.stderr}"
    assert not (home / ".local" / "bin" / "uv").exists()
    combined = (res.stdout + res.stderr).lower()
    assert "checksum" in combined or "sha256" in combined or "digest" in combined


def test_interrupted_download_fails_closed_with_exit_11(tmp_path: Path) -> None:
    """Failed download returns 11 and leaves no installed uv."""
    shims = tmp_path / "shims"
    home = tmp_path / "home"
    _make_fake_uname(shims, "Linux", "x86_64")
    _make_fake_ldd(shims, "ldd (GNU libc) 2.39")
    _write_exec(shims / "curl", "#!/usr/bin/env bash\nexit 18\n")

    res = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[shims], home=home)
    assert res.returncode == 11
    assert not (home / ".local" / "bin" / "uv").exists()


def _populate_minimal_posix_bin(shims: Path) -> None:
    """Populate ``shims`` with basic POSIX utilities (omitting sha256sum/shasum)."""
    bash_path = Path(_find_bash())
    bash_posix = "/usr/bin/bash" if sys.platform == "win32" else _to_posix(bash_path)
    tools = (
        "bash",
        "mkdir",
        "rm",
        "chmod",
        "mktemp",
        "dirname",
        "basename",
        "grep",
        "tar",
        "gzip",
        "cp",
        "ln",
        "tr",
        "cat",
        "touch",
        "ls",
    )
    for tool in tools:
        dest = shims / tool
        if dest.exists():
            continue
        if tool == "bash":
            _write_exec(dest, f'#!/bin/sh\nexec "{bash_posix}" "$@"\n')
            continue
        target: str | None = None
        if sys.platform == "win32":
            for cand in (bash_path.parent / f"{tool}.exe", bash_path.parent / tool):
                if cand.is_file():
                    target = f"/usr/bin/{tool}"
                    break
        else:
            found = shutil.which(tool)
            if found:
                target = _to_posix(Path(found))
        if target:
            _write_exec(dest, f'#!/bin/sh\nexec "{target}" "$@"\n')


def test_unavailable_sha256_verifier_fails_closed_with_exit_11(tmp_path: Path) -> None:
    """When neither ``sha256sum`` nor ``shasum`` exists, fail closed with exit 11."""
    shims = tmp_path / "shims"
    home = tmp_path / "home"
    _make_fake_uname(shims, "Linux", "x86_64")
    _make_fake_ldd(shims, "ldd (GNU libc) 2.39")
    _write_exec(
        shims / "curl",
        """#!/usr/bin/env bash
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
printf 'data' > "$out"
""",
    )
    _populate_minimal_posix_bin(shims)

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        path_prefix=[shims],
        home=home,
        include_system_path=False,
    )
    assert res.returncode == 11, f"Expected 11, got {res.returncode}: {res.stdout}\n{res.stderr}"
    assert "sha256sum" in (res.stdout + res.stderr).lower()
    assert not (home / ".local" / "bin" / "uv").exists()


def test_foreign_gflow_without_uv_refused_with_exit_11(tmp_path: Path) -> None:
    """Foreign pipx ``gflow`` on PATH with no ``uv`` exits 11 and is never invoked."""
    foreign_bin = tmp_path / "pipx" / "venvs" / "gflow-cli" / "bin"
    hit = tmp_path / "foreign_hit"
    _write_exec(
        foreign_bin / "gflow",
        f'#!/usr/bin/env bash\necho hit > "{_to_posix(hit)}"\nexit 0\n',
    )

    res = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[foreign_bin])
    assert res.returncode == 11
    assert not hit.exists(), "Foreign gflow binary must never be executed"
    assert "pipx" in (res.stdout + res.stderr).lower()


def test_conflicting_path_gflow_shadows_uv_tool_exits_11(tmp_path: Path) -> None:
    """When a foreign ``gflow`` shadows the ``uv`` tool launcher, stop with 11."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    foreign_bin = tmp_path / "other_venv" / "bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    foreign_hit = tmp_path / "foreign_hit"

    _make_fake_uv(fake_uv_bin / "uv", tool_bin, uv_log, gflow_log, installed=True)
    _write_exec(tool_bin / "gflow", _make_fake_gflow_script(gflow_log, has_setup=True))
    _write_exec(
        foreign_bin / "gflow",
        f'#!/usr/bin/env bash\necho hit > "{_to_posix(foreign_hit)}"\nexit 0\n',
    )

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        path_prefix=[foreign_bin, fake_uv_bin, tool_bin],
    )
    assert res.returncode == 11
    assert not foreign_hit.exists()
    assert not gflow_log.exists()


def test_bad_configuration_does_not_suggest_upgrade(tmp_path: Path) -> None:
    bindir = tmp_path / "bin"
    log = tmp_path / "gflow.log"
    _make_fake_uv(bindir / "uv", bindir, tmp_path / "uv.log", log, installed=True)
    script = _make_fake_gflow_script(log, has_setup=False).replace("exit 2", "exit 11")
    _write_exec(bindir / "gflow", script)
    result = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[bindir])
    assert result.returncode == 11
    assert "gflow config" in result.stderr
    assert "upgrade" not in result.stderr


def test_mismatched_launcher_stops_before_setup(tmp_path: Path) -> None:
    tool_bin = tmp_path / "guided-setup" / "bin"
    log = tmp_path / "gflow.log"
    _make_fake_uv(tool_bin / "uv", tool_bin, tmp_path / "uv.log", log, installed=True)
    _write_exec(tool_bin / "gflow", _make_fake_gflow_script(log).replace("0.124.0", "0.100.0"))
    result = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[tool_bin])
    assert result.returncode == 11
    assert [line for line in log.read_text().splitlines() if line.startswith("ARGS:")] == [
        "ARGS:--version"
    ]


def test_rerun_preserves_existing_uv_tool_and_propagates_exit_code(tmp_path: Path) -> None:
    """Rerun keeps existing uv tool, does not reinstall/upgrade, propagates setup exit 33."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"

    _make_fake_uv(fake_uv_bin / "uv", tool_bin, uv_log, gflow_log, installed=True)
    _write_exec(
        tool_bin / "gflow",
        _make_fake_gflow_script(gflow_log, has_setup=True, setup_rc=33),
    )

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        path_prefix=[fake_uv_bin, tool_bin],
    )
    assert res.returncode == 33, f"stdout={res.stdout}\nstderr={res.stderr}"
    uv_calls = uv_log.read_text(encoding="utf-8")
    assert "tool install" not in uv_calls
    assert "tool upgrade" not in uv_calls
    assert "gflow update" in (res.stdout + res.stderr)


def test_older_uv_tool_without_setup_unattended_keeps_old_and_exits_11(tmp_path: Path) -> None:
    """Unattended run against older uv tool without ``setup`` keeps it and exits 11."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"

    _make_fake_uv(fake_uv_bin / "uv", tool_bin, uv_log, gflow_log, installed=True)
    _write_exec(
        tool_bin / "gflow",
        _make_fake_gflow_script(gflow_log, has_setup=False, version_rc=0),
    )

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        path_prefix=[fake_uv_bin, tool_bin],
    )
    assert res.returncode == 11
    uv_calls = uv_log.read_text(encoding="utf-8")
    assert "tool upgrade" not in uv_calls
    assert "uv tool upgrade gflow-cli" in (res.stdout + res.stderr)


@pytest.mark.parametrize(
    ("extras", "expected_command"),
    [
        ("", "uv tool install gflow-cli@latest"),
        ("tts", 'uv tool install "gflow-cli[tts]@latest"'),
        ("tts, pptx", 'uv tool install "gflow-cli[tts,pptx]@latest"'),
    ],
)
def test_pinned_uv_tool_without_setup_names_pin_and_reinstall_command(
    tmp_path: Path, extras: str, expected_command: str
) -> None:
    """A version-pinned uv tool gets the pin and an extras-preserving reinstall command."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"

    _make_fake_uv(
        fake_uv_bin / "uv",
        tool_bin,
        uv_log,
        gflow_log,
        installed=True,
        required_spec="==0.123.0",
        extras=extras,
    )
    _write_exec(
        tool_bin / "gflow",
        _make_fake_gflow_script(gflow_log, has_setup=False, version_rc=0),
    )

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        path_prefix=[fake_uv_bin, tool_bin],
    )
    assert res.returncode == 11
    combined = res.stdout + res.stderr
    assert "==0.123.0" in combined
    assert expected_command in combined
    assert "tool upgrade" not in uv_log.read_text(encoding="utf-8")


@pytest.mark.parametrize("spec", [">=0.100", "<0.124", "==0.123.*", ">=0.100, <0.124"])
def test_range_constraint_keeps_the_upgrade_and_names_the_way_out(
    tmp_path: Path, spec: str
) -> None:
    bindir = tmp_path / "bin"
    log = tmp_path / "gflow.log"
    _make_fake_uv(
        bindir / "uv",
        bindir,
        tmp_path / "uv.log",
        log,
        installed=True,
        required_spec=spec,
        extras="tts, pptx",
    )
    _write_exec(bindir / "gflow", _make_fake_gflow_script(log, has_setup=False))
    result = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[bindir])
    assert result.returncode == 11
    assert "Upgrade manually: uv tool upgrade gflow-cli" in result.stderr
    assert spec in result.stderr
    assert 'uv tool install "gflow-cli[tts,pptx]@latest"' in result.stderr


def _refuse_uv_flag(uv: Path, flag: str) -> None:
    """Make the fake ``uv`` reject ``flag`` like a release that does not know it."""
    script = uv.read_text(encoding="utf-8")
    refuse = f'case " $* " in *" {flag} "*) exit 2 ;; esac\n'
    _write_exec(uv, script.replace("pipefail\n", "pipefail\n" + refuse, 1))


def test_older_uv_still_names_the_pin_and_asks_for_extras(tmp_path: Path) -> None:
    """Older uv reports the pin but refuses `--show-extras`."""
    bindir = tmp_path / "bin"
    log = tmp_path / "gflow.log"
    uv = _make_fake_uv(
        bindir / "uv", bindir, tmp_path / "uv.log", log, installed=True, required_spec="==0.123.0"
    )
    _refuse_uv_flag(uv, "--show-extras")
    _write_exec(bindir / "gflow", _make_fake_gflow_script(log, has_setup=False))
    result = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[bindir])
    assert result.returncode == 11
    assert "pinned to ==0.123.0" in result.stderr
    assert "uv tool install gflow-cli@latest" in result.stderr
    # uv 0.5.10 cannot combine extras with `@latest`; `--upgrade` drops the pin there.
    assert 'uv tool install --upgrade "gflow-cli[tts]"' in result.stderr


def test_uv_without_either_list_flag_still_finds_the_tool(tmp_path: Path) -> None:
    bindir = tmp_path / "bin"
    log = tmp_path / "gflow.log"
    uv = _make_fake_uv(bindir / "uv", bindir, tmp_path / "uv.log", log, installed=True)
    _refuse_uv_flag(uv, "--show-version-specifiers")
    _write_exec(bindir / "gflow", _make_fake_gflow_script(log))
    result = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[bindir])
    assert result.returncode == 0, result.stdout + result.stderr


def test_broken_uv_tool_missing_launcher_gives_repair_guidance_exits_11(tmp_path: Path) -> None:
    """When ``uv tool list`` owns ``gflow-cli`` but launcher is missing, exit 11 with guidance."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    _make_fake_uv(fake_uv_bin / "uv", tool_bin, uv_log, gflow_log, installed=True)

    res = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[fake_uv_bin])
    assert res.returncode == 11
    assert "tool install" not in uv_log.read_text(encoding="utf-8")
    assert "reinstall" in (res.stdout + res.stderr).lower()


def test_install_failure_short_circuits_before_setup(tmp_path: Path) -> None:
    """Failed ``uv tool install gflow-cli`` exits 11 and never invokes ``gflow``."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    _make_fake_uv(
        fake_uv_bin / "uv",
        tool_bin,
        uv_log,
        gflow_log,
        installed=False,
        install_rc=1,
    )

    res = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[fake_uv_bin])
    assert res.returncode == 11
    assert not gflow_log.exists()


def test_unsupported_platform_fails_with_exit_11(tmp_path: Path) -> None:
    """Unsupported OS/arch fails closed with exit 11 and manual instructions."""
    shims = tmp_path / "shims"
    _make_fake_uname(shims, "FreeBSD", "amd64")

    res = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[shims])
    assert res.returncode == 11
    assert "uv tool install gflow-cli" in (res.stdout + res.stderr)


def test_help_and_unknown_flags(tmp_path: Path) -> None:
    """``--help`` exits 0; unknown flag exits 2."""
    ok = _run_installer(tmp_path, ["--help"])
    assert ok.returncode == 0
    assert "--non-interactive" in ok.stdout

    bad = _run_installer(tmp_path, ["--not-a-flag"])
    assert bad.returncode == 2


def test_non_executable_uv_is_preserved(tmp_path: Path) -> None:
    home = tmp_path / "home"
    uv = home / ".local/bin/uv"
    uv.parent.mkdir(parents=True)
    uv.write_text("keep")
    _write_exec(tmp_path / "bin/curl", "#!/bin/sh\nexit 88\n")
    result = _run_installer(tmp_path, [], home=home, path_prefix=[tmp_path / "bin"])
    assert result.returncode == 11
    assert "already exists" in result.stderr
    assert uv.read_text() == "keep"


def test_reuses_existing_uv_in_local_bin_off_path_without_download(tmp_path: Path) -> None:
    """Existing ``~/.local/bin/uv`` off PATH is reused without calling curl and gets PATH note."""
    home = tmp_path / "home"
    local_bin = home / ".local" / "bin"
    tool_bin = tmp_path / "tool_bin"
    shims = tmp_path / "shims"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    curl_hit = tmp_path / "curl_hit"

    _make_fake_uv(local_bin / "uv", tool_bin, uv_log, gflow_log, installed=False)
    _write_exec(
        shims / "curl",
        f'#!/usr/bin/env bash\necho hit > "{_to_posix(curl_hit)}"\nexit 99\n',
    )

    res = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[shims], home=home)
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert not curl_hit.exists(), "Should reuse ~/.local/bin/uv instead of downloading"
    assert _to_posix(local_bin) in (res.stdout + res.stderr)


def test_foreign_venv_gflow_when_uv_present_refused_with_exit_11(tmp_path: Path) -> None:
    """When ``uv`` exists without ``gflow-cli`` and a ``.venv`` gflow is on PATH, exit 11."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    venv_bin = tmp_path / "project" / ".venv" / "bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    hit = tmp_path / "venv_hit"

    _make_fake_uv(fake_uv_bin / "uv", tool_bin, uv_log, gflow_log, installed=False)
    _write_exec(
        venv_bin / "gflow",
        f'#!/usr/bin/env bash\necho hit > "{_to_posix(hit)}"\nexit 0\n',
    )

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        path_prefix=[fake_uv_bin, venv_bin],
    )
    assert res.returncode == 11
    assert not hit.exists()
    assert "pip" in (res.stdout + res.stderr).lower()


def test_unowned_launcher_in_tool_bin_refused_with_exit_11(tmp_path: Path) -> None:
    """Unowned executable already in ``uv tool dir --bin`` stops with 11."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    _make_fake_uv(fake_uv_bin / "uv", tool_bin, uv_log, gflow_log, installed=False)
    _write_exec(tool_bin / "gflow", "#!/usr/bin/env bash\nexit 99\n")

    res = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[fake_uv_bin])
    assert res.returncode == 11
    assert "tool install" not in uv_log.read_text(encoding="utf-8")


def test_broken_uv_tool_failing_version_gives_repair_guidance_exits_11(tmp_path: Path) -> None:
    """Existing uv tool whose launcher fails ``--version`` gets repair guidance and exit 11."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    _make_fake_uv(fake_uv_bin / "uv", tool_bin, uv_log, gflow_log, installed=True)
    _write_exec(
        tool_bin / "gflow",
        _make_fake_gflow_script(gflow_log, has_setup=False, version_rc=1),
    )

    res = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[fake_uv_bin, tool_bin])
    assert res.returncode == 11
    assert "reinstall" in (res.stdout + res.stderr).lower()


def test_fresh_install_without_setup_fails_with_exit_11(tmp_path: Path) -> None:
    """Freshly installed gflow lacking ``setup`` fails with exit 11."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    _make_fake_uv(
        fake_uv_bin / "uv",
        tool_bin,
        uv_log,
        gflow_log,
        installed=False,
        gflow_has_setup=False,
    )

    res = _run_installer(tmp_path, ["--non-interactive"], path_prefix=[fake_uv_bin])
    assert res.returncode == 11
    assert "ARGS:setup --help" in gflow_log.read_text(encoding="utf-8")
    assert "ARGS:setup --non-interactive" not in gflow_log.read_text(encoding="utf-8")


@pytest.mark.parametrize("setup_rc", [0, 11, 33, 130])
def test_setup_exit_codes_and_ci_passthrough(tmp_path: Path, setup_rc: int) -> None:
    """``gflow setup`` exit status is propagated verbatim; bare invocation passes ``setup``."""
    fake_uv_bin = tmp_path / "uv_bin"
    tool_bin = tmp_path / "tool_bin"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    _make_fake_uv(
        fake_uv_bin / "uv",
        tool_bin,
        uv_log,
        gflow_log,
        installed=True,
    )
    _write_exec(
        tool_bin / "gflow",
        _make_fake_gflow_script(gflow_log, has_setup=True, setup_rc=setup_rc),
    )

    res = _run_installer(
        tmp_path,
        [],
        path_prefix=[fake_uv_bin, tool_bin],
        extra_env={"CI": "1"},
    )
    assert res.returncode == setup_rc
    assert "ARGS:setup\n" in gflow_log.read_text(encoding="utf-8")


def test_macos_shasum_fallback_verifies_uv_archive(tmp_path: Path) -> None:
    """When only ``shasum`` (macOS) is present, archive verification succeeds."""
    shims = tmp_path / "shims"
    tool_bin = tmp_path / "tool_bin"
    home = tmp_path / "home"
    uv_log = tmp_path / "uv.log"
    gflow_log = tmp_path / "gflow.log"
    asset = "uv-aarch64-apple-darwin.tar.gz"
    expected_digest = UV_0_14_0_DIGESTS[asset]

    _make_fake_uname(shims, "Darwin", "arm64")
    staged_uv = tmp_path / "staged_uv"
    _make_fake_uv(staged_uv, tool_bin, uv_log, gflow_log, installed=False)
    tarball = _make_uv_tarball(tmp_path / asset, asset.removesuffix(".tar.gz"), staged_uv)
    _write_exec(
        shims / "curl",
        f"""#!/usr/bin/env bash
out=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift 2 ;; *) shift ;; esac
done
cp "{_to_posix(tarball)}" "$out"
""",
    )
    _write_exec(
        shims / "shasum",
        f"""#!/usr/bin/env bash
[ "${{1:-}}" = "-a" ] && [ "${{2:-}}" = "256" ] && [ -s "${{3:-}}" ] || exit 1
printf '%s  %s\\n' "{expected_digest.upper()}" "$3"
""",
    )
    _populate_minimal_posix_bin(shims)

    res = _run_installer(
        tmp_path,
        ["--non-interactive"],
        path_prefix=[shims],
        home=home,
        include_system_path=False,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert (home / ".local" / "bin" / "uv").is_file()
