"""``gflow logs clean``: finds session values in saved logs, and removes them only on request."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from gflow_cli.cli import main
from gflow_cli.config import get_settings
from gflow_cli.services import doctor, log_secrets

SECRET = "FAKEVALUE0123456789abcdef"  # noqa: S105  # made up
LEAKS = [
    f"  - cookie: SID={SECRET}; theme=dark",
    f"  - set-cookie: a={SECRET}; Path=/",
    f"  - authorization: Bearer {SECRET}",
    f"  - authorization: SAPISIDHASH 1_{SECRET} SAPISID1PHASH 1_{SECRET}",
    f"sent Bearer {SECRET} to Flow",
    f"wrapped tail __Secure-1PSID={SECRET}; HSID={SECRET}",
    f'g={{"k":"v"}}; __Secure-next-auth.session-token.0={SECRET}',
    f"GET https://flow-content.google/video/x?Expires=1&Signature={SECRET}",
    f"GET https://lh3.googleusercontent.com/asb/{SECRET}",
    f"GET https://flow.google.com/asb/{SECRET}=s512-rw",
    f"GET https://lh3.google.com/rd-asb/{SECRET}=s0",
    f"click img[src$='/asb/{SECRET}'] timed out",
    f'  - cookie: q="v"; x={SECRET}',
    json.dumps({"error": f'lost\n  - cookie: q="v"; x={SECRET}\n  - accept: */*'}),
    f'  - cookie: q=""; x={SECRET}',
    json.dumps(json.dumps({"error": f'  - cookie: q="v"; x={SECRET}'})),
    json.dumps({"event": "x", "error": f"lost\n  - cookie: SID={SECRET}\n  - accept: */*"}),
]
PLAIN = [
    "cookie: none sent",
    "set-cookie: lang=en",
    "authorization: Bearer token required",
    '{"cookie": "none", "path": "a=b"}',
    "the Bearer token expired",
    "GET https://flow.google.com/project/9f0c1d2e?hl=en",
    '{"event": "saved", "path": "C:\\\\out\\\\a.jpg"}',
]


def _run(*args: str | Path) -> Result:
    named = [part for a in args for part in (["--file", str(a)] if isinstance(a, Path) else [a])]
    return CliRunner().invoke(main, ["logs", "clean", *named])


@pytest.mark.parametrize("line", LEAKS)
def test_each_kind_of_value_is_removed_and_never_shown(tmp_path: Path, line: str) -> None:
    log = tmp_path / "run.log"
    log.write_bytes(f"before\r\n{line}\nafter\n".encode())
    found = _run(log)
    assert found.exit_code == 33
    assert SECRET not in found.output
    assert SECRET in log.read_text(encoding="utf-8")  # only read without --yes

    cleaned = _run(log, "--yes")
    assert cleaned.exit_code == 0, cleaned.output
    assert SECRET not in log.read_text(encoding="utf-8")
    assert log.read_bytes().startswith(b"before\r\n")
    assert log.read_bytes().endswith(b"\nafter\n")
    assert _run(log).exit_code == 0
    assert os.listdir(tmp_path) == ["run.log"]


def test_a_dry_run_is_the_default_and_can_be_named(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_text(LEAKS[0], encoding="utf-8")
    for args in ((log,), (log, "--dry-run")):
        result = _run(*args)
        assert result.exit_code == 33
        assert "Dry run" in result.output
    assert json.loads(_run(log, "--json").stdout)["dry_run"] is True
    assert _run(log, "--dry-run", "--yes").exit_code == 2
    assert log.read_text(encoding="utf-8") == LEAKS[0]
    assert "Dry run" not in _run(log, "-y").output


def test_ordinary_lines_stay_byte_for_byte(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    before = "\n".join(PLAIN).encode() + b"\n\xff\xfe not UTF-8\n"
    log.write_bytes(before)
    assert _run(log).exit_code == 0
    log.write_bytes(before + LEAKS[0].encode())
    assert _run(log, "--yes").exit_code == 0
    assert log.read_bytes().startswith(before)


def test_a_log_redirected_by_windows_powershell_is_read(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_text(LEAKS[0], encoding="utf-16")
    assert _run(log, "--yes").exit_code == 0
    assert "SID=" not in log.read_text(encoding="utf-16")


def test_a_utf16_log_without_a_mark_is_reported_not_passed(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_bytes(LEAKS[0].encode("utf-16-le"))
    result = _run(log, "--yes")
    assert result.exit_code == 33
    assert "not plain text" in result.output


def test_a_long_hostile_line_is_read_in_time(tmp_path: Path) -> None:
    line = "cookie: " * 16_000
    started = time.perf_counter()
    log_secrets.redact_line(line)
    assert time.perf_counter() - started < 1.5


def test_a_read_only_log_leaves_no_copy_behind(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    log.write_text(LEAKS[0], encoding="utf-8")
    log.chmod(stat.S_IREAD)
    try:
        _run(log, "--yes")
        assert os.listdir(tmp_path) == ["run.log"]
    finally:
        log.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_a_folder_is_read_for_log_files_only(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.LOG").write_text(LEAKS[0], encoding="utf-8")
    (tmp_path / "notes.md").write_text(LEAKS[0], encoding="utf-8")
    result = _run(tmp_path, "--json")
    payload = json.loads(result.stdout)
    assert result.exit_code == 33
    assert payload["files_checked"] == 1
    assert [Path(f["path"]).name for f in payload["files"]] == ["a.LOG"]


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are a Windows feature")
def test_a_junction_is_not_followed(tmp_path: Path) -> None:
    (tmp_path / "a.log").write_text(LEAKS[0], encoding="utf-8")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(tmp_path / "loop"), str(tmp_path)], check=True)
    assert len(list(log_secrets.log_files([tmp_path]))) == 1


def test_a_log_that_grows_during_the_clean_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "run.log"
    log.write_text(LEAKS[0] + "\n", encoding="utf-8")
    real = log_secrets.tempfile.mkstemp

    def grow(**kwargs: object) -> tuple[int, str]:
        with log.open("a", encoding="utf-8") as stream:
            stream.write("a new line\n")
        return real(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(log_secrets.tempfile, "mkstemp", grow)
    result = _run(log, "--yes")
    assert result.exit_code == 33
    assert "still being written" in result.output
    assert log.read_text(encoding="utf-8").endswith("a new line\n")
    assert os.listdir(tmp_path) == ["run.log"]


def test_a_file_that_cannot_be_replaced_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "run.log"
    log.write_text(LEAKS[0], encoding="utf-8")

    def refuse(*_args: object) -> None:
        raise PermissionError(SECRET)

    monkeypatch.setattr(Path, "replace", refuse)
    result = _run(log, "--yes")
    assert result.exit_code == 33
    assert "PermissionError" in result.output
    assert SECRET not in result.output
    assert os.listdir(tmp_path) == ["run.log"]


@pytest.fixture
def desktop_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(log_secrets.sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    log = tmp_path / "Library" / "Logs" / "Claude" / "mcp-server-gflow.log"
    log.parent.mkdir(parents=True)
    log.write_text(LEAKS[0], encoding="utf-8")
    return log


def test_without_a_path_claude_desktops_logs_are_checked(desktop_log: Path) -> None:
    result = _run()
    assert result.exit_code == 33
    assert desktop_log.name in result.output
    assert _run("--yes").exit_code == 0


def test_doctor_names_the_command(desktop_log: Path) -> None:
    (finding,) = doctor._check_log_secrets()  # pyright: ignore[reportPrivateUsage]
    assert finding.severity == "warn"
    assert "gflow logs clean --yes" in finding.remediation
    log_secrets.scan(desktop_log, clean=True)
    (finding,) = doctor._check_log_secrets()  # pyright: ignore[reportPrivateUsage]
    assert finding.severity == "pass"


def test_the_client_folder_follows_the_mcp_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(log_secrets.sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    logs = tmp_path / "Claude" / "logs"
    logs.mkdir(parents=True)
    for name in ("mcp-server-gflow.log", "mcp-server-other.log", "mcp.log", "main.log"):
        (logs / name).touch()
    assert [p.name for p in log_secrets.client_logs()] == ["mcp-server-gflow.log"]
    get_settings.cache_clear()
