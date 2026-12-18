"""``confirm_or_require_yes``: the terminal check and where the prompt is written."""

from __future__ import annotations

import subprocess
import sys

import pytest
from click.testing import CliRunner

from gflow_cli import _cli_helpers
from gflow_cli.cli import main as cli

MEDIA = "b9458021-fc2d-4d95-ab53-cf844c6f1079"
PROJECT = "7d3d6bd9-a39f-4c2d-b772-146e73e539cf"


def test_closed_stdin_is_not_a_terminal_and_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", None)

    assert _cli_helpers._stdin_is_terminal() is False  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(SystemExit) as exc:
        _cli_helpers.confirm_or_require_yes("Go?", action="go", yes=False, is_json=False)
    assert exc.value.code == 2


class _FakeTty:
    def isatty(self) -> bool:
        return True

    def fileno(self) -> int:
        return 0


def _as_windows_console(
    monkeypatch: pytest.MonkeyPatch, *, get_console_mode: object, osfhandle: object
) -> None:
    """Run the Windows branch of the terminal check on any platform with fake OS modules."""
    import types

    kernel32 = types.SimpleNamespace(GetConsoleMode=get_console_mode)
    fake_ctypes = types.SimpleNamespace(
        c_uint32=lambda: object(),
        byref=lambda obj: obj,
        windll=types.SimpleNamespace(kernel32=kernel32),
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "stdin", _FakeTty())
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)
    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(get_osfhandle=osfhandle))


@pytest.mark.parametrize(("console_mode_result", "expected"), [(1, True), (0, False)])
def test_windows_stdin_is_a_terminal_only_when_it_is_a_console(
    monkeypatch: pytest.MonkeyPatch, console_mode_result: int, expected: bool
) -> None:
    _as_windows_console(
        monkeypatch,
        get_console_mode=lambda _handle, _mode: console_mode_result,
        osfhandle=lambda _fd: 7,
    )

    assert _cli_helpers._stdin_is_terminal() is expected  # pyright: ignore[reportPrivateUsage]


def test_windows_stdin_without_an_os_handle_is_not_a_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _no_handle(_fd: int) -> int:
        raise OSError("bad file descriptor")

    _as_windows_console(monkeypatch, get_console_mode=lambda _h, _m: 1, osfhandle=_no_handle)

    assert _cli_helpers._stdin_is_terminal() is False  # pyright: ignore[reportPrivateUsage]


def test_a_closed_stdin_stream_is_not_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    stream = io.StringIO()
    stream.close()
    monkeypatch.setattr(sys, "stdin", stream)

    assert _cli_helpers._stdin_is_terminal() is False  # pyright: ignore[reportPrivateUsage]


def test_a_posix_tty_is_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "stdin", _FakeTty())

    assert _cli_helpers._stdin_is_terminal() is True  # pyright: ignore[reportPrivateUsage]


@pytest.mark.skipif(sys.platform != "win32", reason="NUL reports isatty() only on Windows")
def test_windows_devnull_stdin_is_not_a_terminal() -> None:
    code = "from gflow_cli._cli_helpers import _stdin_is_terminal; print(_stdin_is_terminal())"
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )

    assert done.stdout.strip() == "False"


def test_the_prompt_goes_to_stderr_so_json_stdout_stays_clean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("gflow_cli._cli_helpers._stdin_is_terminal", lambda: True)
    monkeypatch.setattr("gflow_cli.cli_video._resolve_profile", lambda _p: "p")
    monkeypatch.setattr("gflow_cli.cli_video._make_provider_dir", lambda _p: None)
    args = ["video", "extend", MEDIA, "a wave recedes", "--project", PROJECT, "--json"]

    result = CliRunner().invoke(cli, args, input="n\n")

    assert result.exit_code == 1, result.output
    assert "Submit" not in result.stdout
    assert "Submit 1 extend segment(s)?" in result.stderr
