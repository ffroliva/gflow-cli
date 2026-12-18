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
