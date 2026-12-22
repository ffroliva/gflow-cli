"""``gflow config`` — list, get, set, unset and path over the dotenv files (#1726)."""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner as _CliRunner
from click.testing import Result

from gflow_cli import cli, profile_store, telemetry, telemetry_upload
from gflow_cli.auth import profile_dir
from gflow_cli.cli import main
from gflow_cli.config import reset_settings
from gflow_cli.services.config_keys import is_gflow_key

SECRET = "sk-test-1234567890abcd"


def CliRunner() -> _CliRunner:  # noqa: N802 - drop-in for click.testing.CliRunner
    """A runner with stderr captured apart on every Click version pyproject allows (>=8.1)."""
    if "mix_stderr" in inspect.signature(_CliRunner.__init__).parameters:
        return _CliRunner(mix_stderr=False)  # type: ignore[call-arg]  # Click < 8.2
    return _CliRunner()


@pytest.fixture(autouse=True)
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Path, Path]]:
    """``(<home>/.env, ./.env)`` in an empty home and working directory, environment scrubbed."""
    for name in list(os.environ):
        if is_gflow_key(name) or name.upper() == "DO_NOT_TRACK":
            monkeypatch.delenv(name)
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_UPDATE_CHECK", "0")
    monkeypatch.chdir(work)
    reset_settings()
    yield home / ".env", work / ".env"
    reset_settings()


def _run(*args: str, stdin: bytes | str | None = None) -> Result:
    return CliRunner().invoke(main, ["config", *args], input=stdin)


# --- set: where the value comes from ---------------------------------------------------------


def test_secret_as_an_argument_is_refused_without_repeating_it(files: tuple[Path, Path]) -> None:
    """S1."""
    result = _run("set", "GFLOW_CLI_LLM_API_KEY", SECRET)

    assert result.exit_code == 2
    assert "shell history" in result.output
    assert "rotate" in result.output
    assert SECRET not in result.output
    assert not files[0].exists()


def test_secret_on_a_terminal_is_read_from_a_hidden_prompt(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """S2."""
    prompt = MagicMock(return_value=SECRET)
    monkeypatch.setattr("gflow_cli.cli_config.click.prompt", prompt)
    monkeypatch.setattr("gflow_cli.cli_config._stdin_is_a_terminal", lambda: True)

    result = _run("set", "GFLOW_CLI_LLM_API_KEY")

    assert result.exit_code == 0, result.output
    assert prompt.call_args.kwargs["hide_input"] is True
    assert SECRET not in result.output
    assert f"GFLOW_CLI_LLM_API_KEY={SECRET}" in files[0].read_text(encoding="utf-8")


def test_no_value_and_no_terminal_asks_for_stdin(files: tuple[Path, Path]) -> None:
    """S3: CliRunner's stdin is not a terminal, so nothing may wait on a prompt."""
    result = _run("set", "GFLOW_CLI_LLM_API_KEY")

    assert result.exit_code == 2
    assert "--stdin" in result.output
    assert not files[0].exists()


def test_stdin_drops_a_bom_and_one_trailing_crlf(files: tuple[Path, Path]) -> None:
    """S4: what a PowerShell pipe sends."""
    result = _run("set", "GFLOW_CLI_LLM_API_KEY", "--stdin", stdin=f"﻿{SECRET}\r\n".encode())

    assert result.exit_code == 0, result.output
    assert files[0].read_text(encoding="utf-8") == f"GFLOW_CLI_LLM_API_KEY={SECRET}\n"
    assert SECRET not in result.output


def test_secret_as_an_argument_with_stdin_still_gets_the_rotate_advice(
    files: tuple[Path, Path],
) -> None:
    result = _run("set", "GFLOW_CLI_LLM_API_KEY", SECRET, "--stdin", stdin="other\n")

    assert result.exit_code == 2
    assert "rotate" in result.output
    assert SECRET not in result.output
    assert not files[0].exists()


@pytest.mark.parametrize("piped", ["", "\n"])
def test_an_empty_value_from_stdin_is_refused_and_keeps_the_old_one(
    files: tuple[Path, Path], piped: str
) -> None:
    files[0].write_text(f"GFLOW_CLI_LLM_API_KEY={SECRET}\n", encoding="utf-8")

    result = _run("set", "GFLOW_CLI_LLM_API_KEY", "--stdin", stdin=piped)

    assert result.exit_code == 2
    assert "gflow config unset GFLOW_CLI_LLM_API_KEY" in result.output
    assert files[0].read_text(encoding="utf-8") == f"GFLOW_CLI_LLM_API_KEY={SECRET}\n"


def test_value_and_stdin_together_are_a_usage_error(files: tuple[Path, Path]) -> None:
    """S6."""
    result = _run("set", "GFLOW_CLI_MAX_CREDITS", "5", "--stdin", stdin="6\n")

    assert result.exit_code == 2
    assert not files[0].exists()


def test_set_writes_the_home_file_or_with_local_the_working_directory(
    files: tuple[Path, Path],
) -> None:
    home_env, local_env = files

    assert _run("set", "GFLOW_CLI_MAX_CREDITS", "5").exit_code == 0
    assert _run("set", "GFLOW_CLI_MAX_CREDITS", "6", "--local").exit_code == 0

    assert home_env.read_text(encoding="utf-8") == "GFLOW_CLI_MAX_CREDITS=5\n"
    assert local_env.read_text(encoding="utf-8") == "GFLOW_CLI_MAX_CREDITS=6\n"


def test_invalid_value_is_a_usage_error_naming_the_key(files: tuple[Path, Path]) -> None:
    result = _run("set", "GFLOW_CLI_MAX_CREDITS", "--", "-1")

    assert result.exit_code == 2
    assert "GFLOW_CLI_MAX_CREDITS" in result.output
    assert not files[0].exists()


def test_a_shadowing_source_is_warned_on_stderr(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "1")

    result = _run("set", "GFLOW_CLI_MAX_CREDITS", "5")

    assert result.exit_code == 0
    assert result.stdout == ""
    assert "environment" in result.stderr


def test_an_unwritable_file_is_exit_11(files: tuple[Path, Path]) -> None:
    files[0].mkdir()  # a directory where the file should be

    result = _run("set", "GFLOW_CLI_MAX_CREDITS", "5")

    assert result.exit_code == 11, result.output


# --- delegated keys --------------------------------------------------------------------------


def _config_toml() -> bytes | None:
    path = profile_store.config_path()
    return path.read_bytes() if path.exists() else None


def test_set_profile_matches_auth_use(files: tuple[Path, Path]) -> None:
    """S31: same store, same output."""
    profile_dir("work").mkdir(parents=True)
    by_auth = CliRunner().invoke(main, ["auth", "use", "work"])
    stored = _config_toml()
    profile_store.config_path().unlink()

    by_config = _run("set", "GFLOW_CLI_PROFILE", "work")

    assert by_auth.exit_code == by_config.exit_code == 0
    assert by_config.output == by_auth.output
    assert _config_toml() == stored is not None


def test_set_profile_for_a_missing_profile_matches_auth_use(files: tuple[Path, Path]) -> None:
    """S32."""
    by_auth = CliRunner().invoke(main, ["auth", "use", "ghost"])
    by_config = _run("set", "GFLOW_CLI_PROFILE", "ghost")

    assert by_auth.exit_code == by_config.exit_code == 2
    assert by_config.output == by_auth.output
    assert _config_toml() is None


def test_unset_profile_is_refused_and_names_auth_use(files: tuple[Path, Path]) -> None:
    """S33: no dedicated command unsets the default, so config cannot delegate it."""
    profile_dir("work").mkdir(parents=True)
    assert CliRunner().invoke(main, ["auth", "use", "work"]).exit_code == 0
    stored = _config_toml()

    result = _run("unset", "GFLOW_CLI_PROFILE")

    assert result.exit_code == 2
    assert "`gflow auth use NAME`" in result.output
    assert "config.toml" in result.output
    assert _config_toml() == stored is not None


@pytest.mark.parametrize(
    ("key", "command"),
    [("GFLOW_CLI_PROFILE", "gflow auth use NAME"), ("GFLOW_CLI_TELEMETRY", "gflow telemetry")],
)
def test_empty_stdin_for_a_delegated_key_names_its_dedicated_command(
    files: tuple[Path, Path], key: str, command: str
) -> None:
    result = CliRunner().invoke(main, ["config", "set", key, "--stdin"], input="")

    assert result.exit_code == 2
    assert command in result.output
    assert "config unset" not in result.output


def _telemetry_state(home: Path) -> dict[str, list[bytes] | None]:
    """Each state file's lines after its first, a timestamp; None when absent."""
    names = (telemetry.OFF_FILE, telemetry.CONSENT_FILE)
    return {
        n: (home / n).read_bytes().splitlines()[1:] if (home / n).exists() else None for n in names
    }


def _clear_telemetry_state(home: Path) -> None:
    for name in (telemetry.OFF_FILE, telemetry.CONSENT_FILE):
        (home / name).unlink(missing_ok=True)


@pytest.mark.parametrize(
    ("value", "command"),
    [("off", "off"), ("0", "off"), ("NO", "off"), ("on", "on"), ("true", "on"), ("1", "on")],
)
def test_set_telemetry_matches_the_telemetry_command(
    files: tuple[Path, Path], value: str, command: str
) -> None:
    """S34: same state files, same output."""
    home = files[0].parent
    by_telemetry = CliRunner().invoke(main, ["telemetry", command])
    state = _telemetry_state(home)
    _clear_telemetry_state(home)

    by_config = _run("set", "GFLOW_CLI_TELEMETRY", value)

    assert by_telemetry.exit_code == by_config.exit_code == 0
    assert (by_config.stdout, by_config.stderr) == (by_telemetry.stdout, by_telemetry.stderr)
    assert _telemetry_state(home) == state


def test_set_telemetry_refuses_another_value(files: tuple[Path, Path]) -> None:
    result = _run("set", "GFLOW_CLI_TELEMETRY", "maybe")

    assert result.exit_code == 2
    assert _telemetry_state(files[0].parent) == dict.fromkeys(
        (telemetry.OFF_FILE, telemetry.CONSENT_FILE)
    )


def test_unset_telemetry_is_refused_and_names_the_telemetry_command() -> None:
    """S36."""
    result = _run("unset", "GFLOW_CLI_TELEMETRY")

    assert result.exit_code == 2
    assert "`gflow telemetry on|off`" in result.output


@pytest.mark.parametrize(
    "args",
    [
        ("set", "GFLOW_CLI_PROFILE", "work", "--local"),
        ("unset", "GFLOW_CLI_PROFILE", "--local"),
        ("set", "GFLOW_CLI_TELEMETRY", "off", "--local"),
        ("unset", "GFLOW_CLI_TELEMETRY", "--local"),
    ],
)
def test_local_is_refused_for_a_machine_wide_store(
    files: tuple[Path, Path], args: tuple[str, ...]
) -> None:
    """S37."""
    profile_dir("work").mkdir(parents=True)

    result = _run(*args)

    assert result.exit_code == 2
    assert "machine-wide" in result.output
    assert _config_toml() is None


@pytest.mark.parametrize(
    "content", [b"GFLOW_CLI_MAX_CREDITS=-1\n", b"GFLOW_CLI_MAX_CREDITS=\xff\n"]
)
@pytest.mark.parametrize(
    ("args", "code"),
    [
        (("set", "GFLOW_CLI_PROFILE", "work"), 11),  # the profile store reads Settings
        (("set", "GFLOW_CLI_TELEMETRY", "off"), 0),  # with the home set, nothing reads ./.env
    ],
)
def test_delegated_keys_under_a_broken_file_exit_cleanly(
    files: tuple[Path, Path], content: bytes, args: tuple[str, ...], code: int
) -> None:
    """The bypass in main() lets config run; a delegated store must not crash under it."""
    files[1].write_bytes(content)

    result = _run(*args)

    assert not isinstance(result.exception, Exception), result.exception
    assert result.exit_code == code


def test_set_telemetry_under_a_non_utf8_local_env_exits_11_without_home(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without GFLOW_CLI_HOME the telemetry store resolves the home from ./.env."""
    monkeypatch.delenv("GFLOW_CLI_HOME")
    files[1].write_bytes(b"GFLOW_CLI_MAX_CREDITS=\xff\n")

    result = _run("set", "GFLOW_CLI_TELEMETRY", "off")

    assert not isinstance(result.exception, Exception), result.exception
    assert result.exit_code == 11
    assert "gflow config list --show-origin" in result.stderr


@pytest.mark.parametrize(
    ("key", "refusal"),
    [
        ("GFLOW_CLI_PROJECT_NAME", "environment"),
        ("GFLOW_CLI_HEADLESS", "deprecated"),
        ("GFLOW_CLI_HOME", "--local"),
    ],
)
def test_a_key_set_cannot_write_is_refused_before_stdin_is_read(
    files: tuple[Path, Path], key: str, refusal: str
) -> None:
    """Bytes that are not UTF-8 would fail the read, so the refusal proves stdin is untouched."""
    result = _run("set", key, "--stdin", stdin=b"\xff\n")

    assert result.exit_code == 2
    assert refusal in result.output
    assert "UTF-8" not in result.output


def test_a_key_set_cannot_write_is_refused_before_the_prompt(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = MagicMock(side_effect=AssertionError("prompted"))
    monkeypatch.setattr("gflow_cli.cli_config.click.prompt", prompt)
    monkeypatch.setattr("gflow_cli.cli_config._stdin_is_a_terminal", lambda: True)

    result = _run("set", "GFLOW_CLI_HOME")

    assert result.exit_code == 2
    assert "--local" in result.output
    prompt.assert_not_called()


def test_a_setting_that_is_not_secret_is_prompted_for_in_the_clear(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = MagicMock(return_value="DEBUG")
    monkeypatch.setattr("gflow_cli.cli_config.click.prompt", prompt)
    monkeypatch.setattr("gflow_cli.cli_config._stdin_is_a_terminal", lambda: True)

    result = _run("set", "GFLOW_CLI_LOG_LEVEL")

    assert result.exit_code == 0, result.output
    assert prompt.call_args.kwargs["hide_input"] is False


def test_stdin_that_is_not_utf8_is_a_usage_error(files: tuple[Path, Path]) -> None:
    result = _run("set", "GFLOW_CLI_LLM_API_KEY", "--stdin", stdin=b"sk-\xff-secret\n")

    assert result.exit_code == 2
    assert "UTF-8" in result.output
    assert "secret" not in result.output
    assert not files[0].exists()


# --- startup ---------------------------------------------------------------------------------


def test_config_neither_shows_the_notice_nor_uploads(monkeypatch: pytest.MonkeyPatch) -> None:
    """S38."""
    notice, upload = MagicMock(), MagicMock()
    monkeypatch.setattr(telemetry, "maybe_show_notice", notice)
    monkeypatch.setattr(telemetry_upload, "maybe_upload", upload)

    assert _run("list").exit_code == 0

    notice.assert_not_called()
    upload.assert_not_called()
    assert cli.telemetry is telemetry  # the patched module is the one main() calls
    # positive control: the same mocks see another command
    assert CliRunner().invoke(main, ["docs"]).exit_code == 0
    notice.assert_called_once()
    upload.assert_called_once()


def test_update_does_not_start_the_uploader(monkeypatch: pytest.MonkeyPatch) -> None:
    """The detached uploader runs this install's python.exe, which blocks the update (#2208)."""
    upload = MagicMock()
    monkeypatch.setattr(telemetry_upload, "maybe_upload", upload)
    CliRunner().invoke(main, ["update", "--not-an-option"])
    upload.assert_not_called()


# --- list / get / path -----------------------------------------------------------------------


def test_list_prints_key_value_and_unknown_keys_by_name(files: tuple[Path, Path]) -> None:
    home_env, local_env = files
    home_env.write_text("GFLOW_CLI_MAX_CREDITS=5\n", encoding="utf-8")
    local_env.write_text(f"GFLOW_CLI_LLM_API_KY={SECRET}\n", encoding="utf-8")

    result = _run("list")

    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert "GFLOW_CLI_MAX_CREDITS=5" in lines
    assert lines[lines.index("unknown:") - 1] == ""
    assert any("GFLOW_CLI_LLM_API_KY" in line and str(local_env) in line for line in lines)
    assert SECRET not in result.output


def test_list_show_origin_prefixes_the_absolute_file(files: tuple[Path, Path]) -> None:
    files[0].write_text("GFLOW_CLI_MAX_CREDITS=5\n", encoding="utf-8")

    result = _run("list", "--show-origin")

    assert f"{files[0]}\tGFLOW_CLI_MAX_CREDITS=5" in result.stdout.splitlines()


def test_list_all_includes_defaults() -> None:
    assert "GFLOW_CLI_MAX_CREDITS=" not in _run("list").stdout
    assert "default\tGFLOW_CLI_LOG_LEVEL=" in _run("list", "--all", "--show-origin").stdout


def test_list_json_is_the_service_document(files: tuple[Path, Path]) -> None:
    files[0].write_text(f"GFLOW_CLI_LLM_API_KEY={SECRET}\n", encoding="utf-8")

    result = _run("list", "--json", "--show-origin")

    doc = json.loads(result.stdout)
    assert doc["schema"] == 1
    assert doc["paths"]["home"] == str(files[0])
    row = next(r for r in doc["settings"] if r["key"] == "GFLOW_CLI_LLM_API_KEY")
    assert row["origin"] == "<home>/.env"
    assert SECRET not in result.output


def test_get_prints_the_value_alone(files: tuple[Path, Path]) -> None:
    """S44: warnings and notes never reach stdout."""
    files[1].write_text("GFLOW_CLI_PROJECT_NAME=x\n", encoding="utf-8")  # env-only: has a note
    files[0].write_text("GFLOW_CLI_MAX_CREDITS=5\n", encoding="utf-8")

    assert _run("get", "GFLOW_CLI_MAX_CREDITS").stdout == "5\n"
    noted = _run("get", "GFLOW_CLI_PROJECT_NAME")
    assert noted.stdout == ""
    assert "environment-only" in noted.stderr


def test_get_show_origin_and_json(files: tuple[Path, Path]) -> None:
    files[0].write_text("GFLOW_CLI_MAX_CREDITS=5\n", encoding="utf-8")

    assert _run("get", "GFLOW_CLI_MAX_CREDITS", "--show-origin").stdout == f"{files[0]}\t5\n"
    doc = json.loads(_run("get", "gflow_cli_max_credits", "--json", "--show-origin").stdout)
    assert doc == {
        "key": "GFLOW_CLI_MAX_CREDITS",
        "state": "set",
        "value": "5",
        "effective": "5",
        "sensitive": False,
        "via": None,
        "origin": "<home>/.env",
        "path": str(files[0]),
        "note": None,
    }


def test_get_of_an_unset_key_without_default_exits_1_with_nothing_on_stdout() -> None:
    """S43, as #1735 item 4 changed it: exit 1 when no value applies, as `git config --get`."""
    result = _run("get", "GFLOW_CLI_MAX_CREDITS")

    assert (result.exit_code, result.stdout) == (1, "")


def test_get_of_an_unknown_key_suggests_the_closest() -> None:
    result = _run("get", "GFLOW_CLI_MAX_CREDIT")

    assert result.exit_code == 2
    assert "GFLOW_CLI_MAX_CREDITS" in result.output


def test_set_of_an_unknown_key_is_refused_before_asking_for_a_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompt = MagicMock(return_value="5")
    monkeypatch.setattr("gflow_cli.cli_config.click.prompt", prompt)
    monkeypatch.setattr("gflow_cli.cli_config._stdin_is_a_terminal", lambda: True)

    result = _run("set", "GFLOW_CLI_MAX_CREDIT")

    assert result.exit_code == 2
    assert "did you mean GFLOW_CLI_MAX_CREDITS?" in result.output
    prompt.assert_not_called()


def test_a_typo_of_a_secret_key_with_a_value_gets_the_rotate_advice() -> None:
    secret_typo = _run("set", "GFLOW_CLI_LLM_API_KY", SECRET)
    plain_typo = _run("set", "GFLOW_CLI_MAX_CREDIT", "5")

    assert secret_typo.exit_code == 2
    assert "GFLOW_CLI_LLM_API_KEY" in secret_typo.output
    assert "rotate" in secret_typo.output
    assert SECRET not in secret_typo.output
    assert plain_typo.exit_code == 2
    assert "rotate" not in plain_typo.output


def test_get_json_usage_error_is_one_json_document() -> None:
    result = _run("get", "GFLOW_CLI_MAX_CREDIT", "--json")

    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["exit_code"] == 2


def test_not_utf8_local_file_is_exit_11_and_json_problem_details(
    files: tuple[Path, Path],
) -> None:
    files[1].write_bytes(b"GFLOW_CLI_MAX_CREDITS=\xff\n")

    text = _run("list")
    assert text.exit_code == 11
    assert text.stdout == ""
    assert "Docs:" in text.stderr
    assert _run("path").exit_code == 11
    result = _run("list", "--json")
    assert result.exit_code == 11
    assert str(files[1]) in json.loads(result.stdout)["error"]["detail"]


def test_path_prints_the_file_set_writes(files: tuple[Path, Path]) -> None:
    assert _run("path").stdout == f"{files[0]}\n"
    assert _run("path", "--local").stdout == f"{files[1]}\n"


# --- a broken configuration ------------------------------------------------------------------


def _gflow(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "gflow_cli", *args],
        cwd=cwd,
        env={**os.environ, "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize(
    ("line", "named"),
    [
        ("GFLOW_CLI_MAX_CREDITS=-1", "GFLOW_CLI_MAX_CREDITS"),
        ("GFLOW_CLI_DAEMON_PORT=x", "GFLOW_CLI_DAEMON_PORT"),
        # pydantic reports the canonical spelling for an alias, too
        ("GFLOW_DAEMON_PORT=x", "GFLOW_CLI_DAEMON_PORT"),
    ],
)
def test_the_start_up_error_names_the_key_once(
    files: tuple[Path, Path], line: str, named: str
) -> None:
    files[1].write_text(line + "\n", encoding="utf-8")

    result = CliRunner().invoke(main, ["docs"])

    assert result.exit_code == 11
    assert f" {named} " in result.output, result.output
    assert "GFLOW_CLI_GFLOW" not in result.output


def test_config_repairs_an_invalid_value_that_stops_every_other_command(
    files: tuple[Path, Path],
) -> None:
    """S42: one run through this checkout's interpreter proves the real entry point lets
    config start; the rest runs in-process, as the BDD repair scenario does."""
    local_env = files[1]
    local_env.write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    assert CliRunner().invoke(main, ["docs"]).exit_code == 11  # the control: the value is invalid
    listed = _gflow("config", "list", "--show-origin", cwd=local_env.parent)
    assert listed.returncode == 0, listed.stderr
    assert f"{local_env}\tGFLOW_CLI_MAX_CREDITS=-1" in listed.stdout
    got = _run("get", "GFLOW_CLI_MAX_CREDITS")  # #1735: an invalid value applies nowhere
    assert (got.exit_code, got.stdout) == (1, "")
    assert got.stderr.startswith("note: '-1' is invalid, so other commands stop with exit 11: ")
    unset = _run("unset", "GFLOW_CLI_MAX_CREDITS", "--local")
    assert unset.exit_code == 0, unset.output
    assert CliRunner().invoke(main, ["docs"]).exit_code == 0


def test_unset_removes_an_unknown_key_that_list_reports(files: tuple[Path, Path]) -> None:
    """#1735 item 4."""
    files[1].write_text("GFLOW_CLI_OLD_THING=1\nOTHER=2\n", encoding="utf-8")

    result = _run("unset", "GFLOW_CLI_OLD_THING", "--local")

    assert (result.exit_code, result.stdout) == (
        0,
        f"removed GFLOW_CLI_OLD_THING from {files[1]}\n",
    )
    assert files[1].read_text(encoding="utf-8") == "OTHER=2\n"


def test_get_of_a_refused_value_applies_nothing_and_says_why(files: tuple[Path, Path]) -> None:
    """Review finding: a value its field refuses stops every other command; nothing applies."""
    files[0].write_text("GFLOW_CLI_BROWSER_VISIBILITY=bogus\n", encoding="utf-8")

    text = _run("get", "GFLOW_CLI_BROWSER_VISIBILITY")
    doc = json.loads(_run("get", "GFLOW_CLI_BROWSER_VISIBILITY", "--json").stdout)

    assert (text.exit_code, text.stdout) == (1, "")
    assert text.stderr.startswith("note: 'bogus' is invalid, so other commands stop with exit 11: ")
    assert (doc["state"], doc["value"], doc["effective"]) == ("set", "bogus", None)


@pytest.mark.parametrize(
    "url",
    [
        "https://bob:tokTOK99@api.example.com/v1",
        "https://bob:tok@TOK99@api.example.com/v1",  # an '@' inside the password
        "bob:tokTOK99@api.example.com/v1",  # no scheme: refused, and the note repeats it
    ],
)
def test_url_credentials_never_show_in_get_or_list(files: tuple[Path, Path], url: str) -> None:
    files[0].write_text(f"GFLOW_CLI_LLM_BASE_URL={url}\n", encoding="utf-8")

    outputs = [
        _run("get", "GFLOW_CLI_LLM_BASE_URL"),
        _run("get", "GFLOW_CLI_LLM_BASE_URL", "--json"),
        _run("list"),
        _run("list", "--json", "--show-origin"),
    ]

    for result in outputs:
        assert "TOK99" not in result.stdout + result.stderr
    assert "••••@api.example.com/v1" in outputs[2].stdout


def test_unset_of_an_unknown_key_in_the_other_file_names_the_flag(
    files: tuple[Path, Path],
) -> None:
    """Review finding: the key is in ./.env and --local was left out."""
    files[1].write_text("GFLOW_CLI_OLD_THING=1\n", encoding="utf-8")

    result = _run("unset", "GFLOW_CLI_OLD_THING")

    assert result.exit_code == 2
    assert "GFLOW_CLI_OLD_THING is in ./.env" in result.stderr
    assert "add --local" in result.stderr
    assert "did you mean" not in result.stderr


def test_unset_of_an_unknown_key_when_the_working_directory_is_the_home(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding: one file, read once by the store, still holds the key."""
    monkeypatch.chdir(files[0].parent)
    files[0].write_text("GFLOW_CLI_OLD_THING=1\nOTHER=2\n", encoding="utf-8")

    result = _run("unset", "GFLOW_CLI_OLD_THING")

    assert result.exit_code == 0, result.stderr
    assert files[0].read_text(encoding="utf-8") == "OTHER=2\n"


def test_unset_of_an_unknown_key_warns_when_the_other_file_still_holds_it(
    files: tuple[Path, Path],
) -> None:
    for env_file in files:
        env_file.write_text("GFLOW_CLI_FOOBAR=1\n", encoding="utf-8")

    result = _run("unset", "GFLOW_CLI_FOOBAR")

    assert result.exit_code == 0, result.output
    assert f"warning: GFLOW_CLI_FOOBAR is still in {files[1]}" in result.stderr


def test_prompt_tool_timeout_keys_can_be_set_and_are_validated(files: tuple[Path, Path]) -> None:
    ok = _run("set", "GFLOW_CLI_LLM_TIMEOUT", "45")
    assert ok.exit_code == 0, ok.output
    assert "GFLOW_CLI_LLM_TIMEOUT=45" in files[0].read_text(encoding="utf-8")

    bad = _run("set", "GFLOW_CLI_LLM_MAX_TOTAL_SECONDS", "0")
    assert bad.exit_code != 0


# --- #1746: one home for every file; empty path settings mean unset --------------------------


def test_get_home_ignores_line_in_home_env_and_notes_no_effect(
    files: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import paths

    default = files[0].parent
    files[0].write_text(f"GFLOW_CLI_HOME={tmp_path / 'moved'}\n", encoding="utf-8")
    monkeypatch.delenv("GFLOW_CLI_HOME")
    monkeypatch.setattr(paths, "default_home", lambda: default)

    result = _run("get", "GFLOW_CLI_HOME")

    assert result.exit_code == 0, result.output
    assert result.stdout == f"{default}\n"
    assert "no effect from <home>/.env" in result.stderr


def test_get_db_path_ignores_home_line_in_home_env(
    files: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import paths

    default = files[0].parent
    files[0].write_text(f"GFLOW_CLI_HOME={tmp_path / 'moved'}\n", encoding="utf-8")
    monkeypatch.delenv("GFLOW_CLI_HOME")
    monkeypatch.setattr(paths, "default_home", lambda: default)

    result = _run("get", "GFLOW_CLI_DB_PATH")

    assert result.exit_code == 0, result.output
    assert result.stdout == f"{default / 'gflow.db'}\n"


def test_get_empty_db_path_prints_default_database_not_cwd(files: tuple[Path, Path]) -> None:
    files[1].write_text("GFLOW_CLI_DB_PATH=\n", encoding="utf-8")

    result = _run("get", "GFLOW_CLI_DB_PATH")

    assert result.exit_code == 0, result.output
    assert result.stdout == f"{files[0].parent / 'gflow.db'}\n"
    assert "empty; the default applies" in result.stderr


def test_get_empty_output_dir_prints_default_output_dir_not_cwd(
    files: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import paths

    default_out = tmp_path / "default-output"
    monkeypatch.setattr(paths, "default_output_dir", lambda: default_out)
    files[1].write_text("GFLOW_CLI_OUTPUT_DIR=\n", encoding="utf-8")

    result = _run("get", "GFLOW_CLI_OUTPUT_DIR")

    assert result.exit_code == 0, result.output
    assert result.stdout == f"{default_out}\n"
    assert "empty; the default applies" in result.stderr


def test_get_empty_har_path_exits_1_with_no_value_not_cwd(files: tuple[Path, Path]) -> None:
    files[1].write_text("GFLOW_CLI_HAR_PATH=\n", encoding="utf-8")

    result = _run("get", "GFLOW_CLI_HAR_PATH")

    assert (result.exit_code, result.stdout) == (1, "")
    assert "empty; no value applies" in result.stderr


def test_list_without_all_shows_the_ineffective_home_line(
    files: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import paths

    files[0].write_text(f"GFLOW_CLI_HOME={tmp_path / 'moved'}\n", encoding="utf-8")
    monkeypatch.delenv("GFLOW_CLI_HOME")
    monkeypatch.setattr(paths, "default_home", lambda: files[0].parent)

    result = _run("list")

    assert result.exit_code == 0, result.output
    assert f"GFLOW_CLI_HOME={files[0].parent}\n" in result.stdout
    assert "GFLOW_CLI_HOME: no effect from <home>/.env" in result.stderr


# --- #2084: --env-file, GFLOW_CLI_ENV_FILE, and trailing global options ----------------------


@pytest.mark.parametrize("position", ["before", "after", "equals"])
def test_env_file_option_before_and_after_subcommand(
    files: tuple[Path, Path], tmp_path: Path, position: str
) -> None:
    named = tmp_path / "custom.env"
    named.write_text("GFLOW_CLI_MAX_CREDITS=42\n", encoding="utf-8")
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=99\n", encoding="utf-8")

    cmd = ["config", "get", "GFLOW_CLI_MAX_CREDITS", "--show-origin", "--json"]
    if position == "before":
        args = ["--env-file", str(named), *cmd]
    elif position == "after":
        args = [*cmd, "--env-file", str(named)]
    else:
        args = [*cmd, f"--env-file={named}"]
    res = CliRunner().invoke(main, args)
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["effective"] == "42"
    assert payload["origin"] == "env-file"
    assert payload["path"] == str(named.absolute())


def test_env_file_local_commands_target_named_file(
    files: tuple[Path, Path], tmp_path: Path
) -> None:
    named = tmp_path / "custom.env"
    named.write_text("GFLOW_CLI_MAX_CREDITS=42\n", encoding="utf-8")
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=99\n", encoding="utf-8")

    path_res = CliRunner().invoke(main, ["config", "path", "--local", "--env-file", str(named)])
    assert path_res.exit_code == 0, path_res.output
    assert path_res.stdout.strip() == str(named.absolute())

    set_res = CliRunner().invoke(
        main, ["config", "set", "GFLOW_CLI_CONCURRENCY", "2", "--local", "--env-file", str(named)]
    )
    assert set_res.exit_code == 0, set_res.output
    assert "GFLOW_CLI_CONCURRENCY=2" in named.read_text(encoding="utf-8")
    assert "GFLOW_CLI_CONCURRENCY" not in files[1].read_text(encoding="utf-8")

    unset_res = CliRunner().invoke(
        main, ["config", "unset", "GFLOW_CLI_CONCURRENCY", "--local", "--env-file", str(named)]
    )
    assert unset_res.exit_code == 0, unset_res.output
    assert "GFLOW_CLI_CONCURRENCY" not in named.read_text(encoding="utf-8")


def test_env_file_missing_or_empty_exits_11_even_for_config(
    files: tuple[Path, Path], tmp_path: Path
) -> None:
    missing = tmp_path / "missing.env"
    res = CliRunner().invoke(main, ["config", "list", "--env-file", str(missing)])
    assert res.exit_code == 11
    assert missing.name in res.stderr  # Rich wraps the full path

    res_json = CliRunner().invoke(main, ["--env-file", str(missing), "config", "list", "--json"])
    assert res_json.exit_code == 11
    assert str(missing) in json.loads(res_json.stdout)["error"]["detail"]

    empty = CliRunner().invoke(main, ["--env-file", "", "config", "list"])
    assert empty.exit_code == 11
    assert "empty" in empty.stderr.lower()


def test_invalid_value_in_named_env_file_can_still_be_repaired_by_config(
    files: tuple[Path, Path], tmp_path: Path
) -> None:
    from gflow_cli.services.config_store import quote_arg

    named = tmp_path / "bad val.env"
    named.write_text("GFLOW_CLI_MAX_CREDITS=-5\n", encoding="utf-8")

    other = CliRunner().invoke(main, ["--env-file", str(named), "models", "list"])
    assert other.exit_code == 11
    assert "GFLOW_CLI_MAX_CREDITS" in other.stderr
    assert f"--local --env-file {quote_arg(str(named.absolute()))}" in other.stderr

    listed = CliRunner().invoke(main, ["config", "list", "--env-file", str(named)])
    assert listed.exit_code == 0, listed.output
    assert "GFLOW_CLI_MAX_CREDITS=-5" in listed.stdout

    repaired = CliRunner().invoke(
        main, ["config", "set", "GFLOW_CLI_MAX_CREDITS", "10", "--local", "--env-file", str(named)]
    )
    assert repaired.exit_code == 0, repaired.output
    assert "GFLOW_CLI_MAX_CREDITS=10" in named.read_text(encoding="utf-8")


def test_home_repair_via_named_env_file_keeps_env_file_without_local(
    files: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.config_store import quote_arg

    moved_home = tmp_path / "moved-home"
    moved_home.mkdir()
    (moved_home / ".env").write_text("GFLOW_CLI_MAX_CREDITS=-5\n", encoding="utf-8")
    named = tmp_path / "custom home.env"
    named.write_text(f"GFLOW_CLI_HOME={moved_home}\n", encoding="utf-8")
    monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)

    res = CliRunner().invoke(main, ["--env-file", str(named), "models", "list"])
    assert res.exit_code == 11
    assert f"--env-file {quote_arg(str(named.absolute()))}" in res.stderr
    assert "--local" not in res.stderr


def test_config_path_reports_non_utf8_cwd_env_as_exit_11(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)
    files[1].write_bytes(b"GFLOW_CLI_HOME=\xff\n")

    res = _run("path")

    assert res.exit_code == 11
    assert "not valid UTF-8" in res.stderr


def test_quote_arg_uses_shell_safe_quoting(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.services import config_store

    monkeypatch.setattr(config_store.sys, "platform", "linux")
    assert config_store.quote_arg("/tmp/a b.env") == "'/tmp/a b.env'"
    monkeypatch.setattr(config_store.sys, "platform", "win32")
    assert config_store.quote_arg(r"C:\tmp\plain.env") == r"C:\tmp\plain.env"
    assert config_store.quote_arg(r"C:\tmp\a b.env") == r'"C:\tmp\a b.env"'


def test_hoist_global_options_preserves_update_v_and_double_dash() -> None:
    from gflow_cli.cli import _hoist_global_options

    assert _hoist_global_options(main, ["config", "list", "-v"]) == ["-v", "config", "list"]
    assert _hoist_global_options(main, ["config", "list", "--verbose"]) == [
        "--verbose",
        "config",
        "list",
    ]
    assert _hoist_global_options(main, ["update", "-v"]) == ["update", "-v"]
    assert _hoist_global_options(main, ["update", "--verbose"]) == ["update", "--verbose"]
    assert _hoist_global_options(
        main, ["config", "set", "GFLOW_CLI_MAX_CREDITS", "--", "--env-file"]
    ) == ["config", "set", "GFLOW_CLI_MAX_CREDITS", "--", "--env-file"]
    # Short cluster ending in a value-taking option consumes the next token (-v).
    assert _hoist_global_options(main, ["media", "trash", "id1", "-yo", "-v"]) == [
        "media",
        "trash",
        "id1",
        "-yo",
        "-v",
    ]
    # Short cluster where the value is already attached (-nv) leaves a trailing -v global.
    assert _hoist_global_options(main, ["image", "t2i", "cat", "-nv", "-v"]) == [
        "-v",
        "image",
        "t2i",
        "cat",
        "-nv",
    ]
    # Short cluster with inline '=' consumes no next token, so trailing -v is hoisted.
    assert _hoist_global_options(main, ["media", "trash", "id1", "-yo=json", "-v"]) == [
        "-v",
        "media",
        "trash",
        "id1",
        "-yo=json",
    ]


def test_env_file_without_a_path_is_a_usage_error(files: tuple[Path, Path]) -> None:
    """Moved to the front, the bare option would take the command's own name as its path."""
    for argv in (["models", "--env-file"], ["config", "list", "--env-file", "--", "x"]):
        res = CliRunner().invoke(main, argv)
        assert res.exit_code == 2, argv
        assert "'--env-file' requires an argument" in res.output


def test_doctor_repairs_name_the_env_file_in_use(
    files: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.config import set_env_file
    from gflow_cli.services import config_store, doctor

    home = tmp_path / "named-home"
    home.mkdir()
    (home / ".env").write_text("GFLOW_CLI_HOME=x\nFLOW_CLI_TYPO=1\n", encoding="utf-8")
    named = tmp_path / "custom.env"
    named.write_text(f"GFLOW_CLI_HOME={home}\nGFLOW_CLI_MAX_CREDIT=1\n", encoding="utf-8")
    monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)
    set_env_file(named)
    try:
        hints = [f.remediation for f in doctor._check_unknown_keys()]
    finally:
        set_env_file(None)
    flag = f" --env-file {config_store.quote_arg(str(named))}"
    assert len(hints) == 3
    assert hints[0].endswith(f"unset GFLOW_CLI_MAX_CREDIT --local{flag}")
    assert hints[1].endswith(f"unset FLOW_CLI_TYPO{flag}")
    assert f"`gflow config unset GFLOW_CLI_HOME{flag}`" in hints[2]
    assert "./.env" not in hints[2]


def test_shell_completion_survives_an_unfinished_env_file() -> None:
    env = {"_GFLOW_COMPLETE": "bash_complete", "COMP_WORDS": "gflow --env-file ", "COMP_CWORD": "2"}
    res = CliRunner().invoke(main, prog_name="gflow", env=env)
    assert res.exit_code == 0, res.output
    assert "requires an argument" not in res.output
