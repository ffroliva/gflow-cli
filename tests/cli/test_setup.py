"""`gflow setup`: the onboarding wizard. Children are stubbed at ``_run_child``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result

from gflow_cli import cli_setup, profile_store
from gflow_cli.cli import main
from gflow_cli.errors import ConfigurationError

LOGIN = ["auth", "login", "--browser", "chrome"]
CURSOR = ["mcp", "setup", "--target", "cursor"]
CODEX = ["mcp", "setup", "--target", "codex"]
DOCTOR = ["doctor"]


class Wizard:
    """A fresh machine with Chrome, a display, a terminal and no profile or assistant."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.patch = monkeypatch
        self.calls: list[list[str]] = []
        self.codes: dict[str, int] = {}
        monkeypatch.delenv("CI", raising=False)
        self.set("find_chrome_executable", lambda: "/opt/chrome")
        self.set("has_display", lambda: True)
        self.terminal(stdin=True, stdout=True)
        self.clients()
        monkeypatch.setattr("gflow_cli.mcp.setup.gflow_command", lambda: str(Path.cwd() / "gflow"))
        self.set("_run_child", self._child)

    def _child(self, *args: str) -> int:
        self.calls.append(list(args))
        code = self.codes.get(" ".join(args), 0)
        if code == 130:
            raise KeyboardInterrupt
        return code

    def set(self, name: str, value: Callable[..., Any]) -> None:
        self.patch.setattr(cli_setup, name, value)

    def terminal(self, *, stdin: bool, stdout: bool) -> None:
        owner = "gflow_cli.cli_auth_upload_terms"
        self.patch.setattr(f"{owner}._stdin_is_a_terminal", lambda: stdin)
        self.patch.setattr(f"{owner}._stdout_is_a_terminal", lambda: stdout)

    def clients(self, *names: str) -> None:
        self.patch.setattr("gflow_cli.mcp.setup.detect", lambda: list(names))

    def run(self, *args: str, answers: str = "") -> Result:
        return CliRunner().invoke(main, ["setup", *args], input=answers)


@pytest.fixture
def wizard(monkeypatch: pytest.MonkeyPatch) -> Wizard:
    return Wizard(monkeypatch)


def test_setup_help() -> None:
    result = CliRunner().invoke(main, ["setup", "--help"])
    assert result.exit_code == 0
    assert "--non-interactive" in result.output


@pytest.mark.parametrize("why", ["flag", "ci", "stdin", "stdout"])
@pytest.mark.parametrize("code", [0, 11, 33])
def test_unattended_only_runs_doctor(wizard: Wizard, why: str, code: int) -> None:
    wizard.clients("cursor")
    wizard.codes["doctor"] = code
    wizard.terminal(stdin=why != "stdin", stdout=why != "stdout")
    if why == "ci":
        wizard.patch.setenv("CI", "true")
    result = wizard.run(*(["--non-interactive"] if why == "flag" else []), answers="y\n1\ny\n")
    assert wizard.calls == [DOCTOR]
    assert result.exit_code == code
    assert "[y/N]" not in result.output
    assert "empty to skip" not in result.output


def test_unattended_interrupt_exits_130(wizard: Wizard) -> None:
    wizard.codes["doctor"] = 130
    assert wizard.run("--non-interactive").exit_code == 130


def test_selected_clients_are_deduplicated_and_configured_one_by_one(wizard: Wizard) -> None:
    wizard.clients("cursor", "codex")
    result = wizard.run(answers="n\n1,2,1\ny\n")
    assert wizard.calls == [CURSOR, CODEX, DOCTOR]
    assert result.exit_code == 0
    assert "Restart cursor, codex" in result.output
    assert "codex plugin add gflow@gflow-cli" in result.output


def test_sign_in_needs_consent_and_defaults_to_no(wizard: Wizard) -> None:
    assert wizard.run(answers="\n").exit_code == 0
    assert wizard.calls == [DOCTOR]


def test_accepted_sign_in_runs_once(wizard: Wizard) -> None:
    result = wizard.run(answers="y\n")
    assert wizard.calls == [LOGIN, DOCTOR]
    assert result.exit_code == 0


@pytest.mark.parametrize(
    ("name", "value", "hint"),
    [
        ("find_chrome_executable", None, "Google Chrome was not found"),
        ("has_display", False, "no display"),
    ],
)
def test_no_browser_or_display_skips_sign_in(
    wizard: Wizard, name: str, value: object, hint: str
) -> None:
    wizard.set(name, lambda: value)
    result = wizard.run(answers="y\n")
    assert wizard.calls == [DOCTOR]
    assert hint in result.output
    assert result.exit_code == 0


def test_a_bad_chrome_override_is_a_failure(wizard: Wizard) -> None:
    def refuse() -> str:
        raise ConfigurationError("CHROME_BINARY names nothing")

    wizard.set("find_chrome_executable", refuse)
    result = wizard.run()
    assert wizard.calls == [DOCTOR]
    assert result.exit_code == 11
    assert "CHROME_BINARY names nothing" in result.output


def test_an_existing_profile_is_kept(wizard: Wizard) -> None:
    profile = profile_store.default_profile_root() / "profile_work"
    profile.mkdir(parents=True)
    result = wizard.run(answers="y\n")
    assert wizard.calls == [DOCTOR]
    assert "gflow auth status --profile work" in result.output
    assert list(profile.iterdir()) == []


def test_the_gemini_history_folder_is_not_a_profile(wizard: Wizard) -> None:
    from gflow_cli.cli import _login_profile_name
    from gflow_cli.services.image_ports import GEMINI_PROFILE

    (profile_store.default_profile_root() / f"profile_{GEMINI_PROFILE}").mkdir(parents=True)
    result = wizard.run(answers="y\n")
    assert wizard.calls == [[*LOGIN, "--profile", "default"], DOCTOR]
    assert "gflow auth use default" in result.output
    assert _login_profile_name(wizard.calls[0][-1]) == "default"
    wizard.calls.clear()
    wizard.patch.setenv("GFLOW_CLI_PROFILE", "work")
    wizard.run(answers="y\n")
    assert wizard.calls == [LOGIN, DOCTOR]
    assert _login_profile_name(None) == "work"


def test_first_failure_wins_and_the_rest_still_runs(wizard: Wizard) -> None:
    wizard.clients("cursor", "codex")
    wizard.codes = {" ".join(LOGIN): 5, " ".join(CURSOR): 11, "doctor": 33}
    result = wizard.run(answers="y\n1,2\ny\n")
    assert wizard.calls == [LOGIN, CURSOR, CODEX, DOCTOR]
    assert result.exit_code == 5
    assert "Setup finished." not in result.output
    assert "gflow mcp setup --target cursor" in result.output  # the recovery command


def test_one_client_failure_exits_11(wizard: Wizard) -> None:
    wizard.clients("cursor", "codex")
    wizard.codes = {" ".join(CURSOR): 11}
    result = wizard.run(answers="n\n1,2\ny\n")
    assert wizard.calls == [CURSOR, CODEX, DOCTOR]
    assert result.exit_code == 11


@pytest.mark.parametrize("code", [7, 33])
def test_doctor_status_is_kept_when_nothing_failed_before(wizard: Wizard, code: int) -> None:
    wizard.codes["doctor"] = code
    result = wizard.run(answers="n\n")
    assert result.exit_code == code
    assert "Setup finished." not in result.output


@pytest.mark.parametrize("bad", ["3", "0", "x", "1,,2", "-1", "²"])
def test_an_unknown_selection_is_asked_again(wizard: Wizard, bad: str) -> None:
    wizard.clients("cursor", "codex")
    result = wizard.run(answers=f"n\n{bad}\n2\ny\n")
    assert wizard.calls == [CODEX, DOCTOR]
    assert "Error:" in result.output


@pytest.mark.parametrize("answers", ["n\n\n", "n\n1\nn\n"])
def test_empty_selection_or_declined_preview_writes_nothing(wizard: Wizard, answers: str) -> None:
    wizard.clients("cursor")
    assert wizard.run(answers=answers).exit_code == 0
    assert wizard.calls == [DOCTOR]


@pytest.mark.parametrize("answers", ["", "n\n", "n\n1\n"])
def test_end_of_input_cancels_pending_writes(wizard: Wizard, answers: str) -> None:
    wizard.clients("cursor")
    result = wizard.run(answers=answers)
    assert result.exit_code == 130
    assert wizard.calls == []


def test_ctrl_c_in_a_step_stops_the_rest_and_reports_what_was_done(wizard: Wizard) -> None:
    wizard.clients("cursor", "codex")
    wizard.codes[" ".join(CODEX)] = 130
    result = wizard.run(answers="n\n1,2\ny\n")
    assert wizard.calls == [CURSOR, CODEX]
    assert result.exit_code == 130
    assert "Done: cursor" in result.output


def _temporary_launcher() -> str:
    raise ConfigurationError("gflow is running from a temporary uvx environment")


@pytest.mark.parametrize("launcher", [lambda: "gflow", _temporary_launcher])
def test_no_stable_launcher_means_no_client_write(
    wizard: Wizard, launcher: Callable[[], str]
) -> None:
    wizard.clients("cursor")
    wizard.patch.setattr("gflow_cli.mcp.setup.gflow_command", launcher)
    result = wizard.run(answers="n\n1\ny\n")
    assert wizard.calls == [DOCTOR]
    assert result.exit_code == 11
    assert "uv tool install gflow-cli" in result.output


# --- the child boundary -----------------------------------------------------


def test_a_real_child_returns_its_own_status() -> None:
    assert cli_setup._run_child("no-such-command") == 2  # pyright: ignore[reportPrivateUsage]


class _FakeChild:
    seen: dict[str, Any] = {}
    waits: list[object] = []

    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        self.seen.update(argv=argv, env=env)
        self.killed = False

    def __enter__(self) -> _FakeChild:
        return self

    def __exit__(self, *_: object) -> None: ...

    def wait(self, timeout: float | None = None) -> int:
        _FakeChild.waits.append(timeout)
        outcome = _FakeChild.seen["outcomes"].pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def kill(self) -> None:
        _FakeChild.seen["killed"] = True


@pytest.fixture
def child(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    _FakeChild.seen, _FakeChild.waits = {}, []
    monkeypatch.setattr("gflow_cli.cli_setup.subprocess.Popen", _FakeChild)
    return _FakeChild.seen


def test_child_is_this_install_and_keeps_the_env_file(
    child: dict[str, Any], tmp_path: Path
) -> None:
    import sys

    from gflow_cli.config import set_env_file

    env_file = tmp_path / "other.env"
    child["outcomes"] = [33]
    set_env_file(env_file)
    try:
        assert cli_setup._run_child("doctor") == 33  # pyright: ignore[reportPrivateUsage]
    finally:
        set_env_file(None)
    assert child["argv"] == [sys.executable, "-P", "-m", "gflow_cli.cli", "doctor"]
    assert child["env"]["GFLOW_CLI_ENV_FILE"] == str(env_file)


@pytest.mark.parametrize("code", [130, -2])
def test_an_interrupted_child_stops_setup(child: dict[str, Any], code: int) -> None:
    child["outcomes"] = [code]
    with pytest.raises(KeyboardInterrupt):
        cli_setup._run_child("doctor")  # pyright: ignore[reportPrivateUsage]


def test_ctrl_c_lets_the_child_close_its_browser_first(child: dict[str, Any]) -> None:
    child["outcomes"] = [KeyboardInterrupt(), 1]
    with pytest.raises(KeyboardInterrupt):
        cli_setup._run_child("auth", "login")  # pyright: ignore[reportPrivateUsage]
    assert _FakeChild.waits[0] is None
    assert _FakeChild.waits[1] is not None
    assert "killed" not in child


def test_ctrl_c_kills_a_child_that_does_not_stop(child: dict[str, Any]) -> None:
    from subprocess import TimeoutExpired

    child["outcomes"] = [KeyboardInterrupt(), TimeoutExpired("gflow", 1)]
    with pytest.raises(KeyboardInterrupt):
        cli_setup._run_child("auth", "login")  # pyright: ignore[reportPrivateUsage]
    assert child["killed"] is True


def test_rerun_leaves_a_configured_client_byte_identical(
    wizard: Wizard, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The real `mcp setup` behind the wizard, in this process, against a disposable home."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    config = tmp_path / ".cursor" / "mcp.json"
    config.parent.mkdir()
    config.write_text('{"mcpServers": {"other": {"env": {"TOKEN": "s3cret"}}}}', encoding="utf-8")
    wizard.clients("cursor")

    def in_process(*args: str) -> int:
        return 0 if args == ("doctor",) else CliRunner().invoke(main, list(args)).exit_code

    wizard.set("_run_child", in_process)
    first = wizard.run(answers="n\n1\ny\n")
    written = config.read_bytes()
    second = wizard.run(answers="n\n1\ny\n")
    assert first.exit_code == second.exit_code == 0
    assert b'"gflow"' in written
    assert config.read_bytes() == written
    assert "s3cret" not in first.output + second.output
