"""``gflow clean-logs``: finds session values in saved logs, and removes them only on request."""

from __future__ import annotations

import json
import os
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
    f"GET https://flow-content.google/video/x?Expires=1&Signature={SECRET}",
    f"GET https://lh3.googleusercontent.com/asb/{SECRET}",
    json.dumps({"event": "x", "error": f"lost\n  - cookie: SID={SECRET}\n  - accept: */*"}),
]
PLAIN = [
    "cookie: none sent",
    "the Bearer token expired",
    "GET https://flow.google.com/project/9f0c1d2e?hl=en",
    '{"event": "saved", "path": "C:\\\\out\\\\a.jpg"}',
]


def _run(*args: str | Path) -> Result:
    return CliRunner().invoke(main, ["clean-logs", *map(str, args)])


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


def test_a_folder_is_read_for_log_files_only(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.LOG").write_text(LEAKS[0], encoding="utf-8")
    (tmp_path / "notes.md").write_text(LEAKS[0], encoding="utf-8")
    result = _run(tmp_path, "--json")
    payload = json.loads(result.stdout)
    assert result.exit_code == 33
    assert payload["files_checked"] == 1
    assert [Path(f["path"]).name for f in payload["files"]] == ["a.LOG"]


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
    assert "gflow clean-logs --yes" in finding.remediation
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
    (logs / "mcp.log").touch()
    (logs / "main.log").touch()
    assert [p.name for p in log_secrets.client_logs()] == ["mcp.log"]
    get_settings.cache_clear()
