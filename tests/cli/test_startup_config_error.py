"""The start-up configuration error (#1735 item 3): a value that stops every command but
``gflow config`` names itself, its source and its repair, in text and ``--json``, masked.
"""

from __future__ import annotations

import inspect
import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner as _CliRunner
from click.testing import Result
from pydantic import ValidationError

from gflow_cli import cli
from gflow_cli.cli import main
from gflow_cli.config import Settings, reset_settings
from gflow_cli.services.config_keys import is_gflow_key

PROXY_SECRET = "hunter2secret"
PROXY = f"http://user:{PROXY_SECRET}@127.0.0.1:9"
REASON = "Input should be greater than or equal to 0"
DOCS = "Docs: gflow docs configuration"


def CliRunner() -> _CliRunner:  # noqa: N802 - drop-in for click.testing.CliRunner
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


def _run(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


def _text(result: Result) -> list[str]:
    """The error's own lines on stderr, without the structured log line."""
    return [line for line in result.stderr.splitlines() if "error_raised" not in line]


def test_local_file_value_names_the_file_and_both_repairs(files: tuple[Path, Path]) -> None:
    """S1."""
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    result = _run("docs")

    assert result.exit_code == 11
    assert result.stdout == ""
    assert _text(result) == [
        f"Configuration error: GFLOW_CLI_MAX_CREDITS=-1 in ./.env ({files[1]}):",
        f"  {REASON}",
        "-> Fix it: gflow config set GFLOW_CLI_MAX_CREDITS <value> --local",
        "   or use the default: gflow config unset GFLOW_CLI_MAX_CREDITS --local",
        DOCS,
    ]


def test_home_file_value_repairs_without_local(files: tuple[Path, Path]) -> None:
    """S2."""
    files[0].write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    result = _run("docs")

    assert result.exit_code == 11
    assert _text(result)[0] == (
        f"Configuration error: GFLOW_CLI_MAX_CREDITS=-1 in <home>/.env ({files[0]}):"
    )
    assert _text(result)[2:4] == [
        "-> Fix it: gflow config set GFLOW_CLI_MAX_CREDITS <value>",
        "   or use the default: gflow config unset GFLOW_CLI_MAX_CREDITS",
    ]


def test_environment_value_is_unset_in_the_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """S3."""
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "-1")

    result = _run("docs")

    assert result.exit_code == 11
    assert _text(result) == [
        "Configuration error: GFLOW_CLI_MAX_CREDITS=-1 in the environment:",
        f"  {REASON}",
        "-> Fix it: unset GFLOW_CLI_MAX_CREDITS in your shell environment",
        DOCS,
    ]


def test_aliased_spelling_is_named_as_written_once(files: tuple[Path, Path]) -> None:
    """S4: pydantic reports the first alias choice; the file holds the other one."""
    files[1].write_text("GFLOW_DAEMON_PORT=http\n", encoding="utf-8")

    result = _run("docs")

    assert result.exit_code == 11
    headline = f"Configuration error: GFLOW_DAEMON_PORT=http in ./.env ({files[1]}):"
    assert _text(result)[0] == headline
    assert "GFLOW_CLI_GFLOW" not in result.stderr
    assert "gflow config unset GFLOW_CLI_DAEMON_PORT --local" in result.stderr


def test_deprecated_key_offers_only_unset(files: tuple[Path, Path]) -> None:
    """S6: `gflow config set` refuses a deprecated key."""
    files[1].write_text("GFLOW_CLI_PREFER_CLASSIC=maybe\n", encoding="utf-8")

    result = _run("docs")

    assert result.exit_code == 11
    assert _text(result)[2:] == [
        "-> Fix it: gflow config unset GFLOW_CLI_PREFER_CLASSIC --local",
        DOCS,
    ]


def test_error_without_a_field_offers_no_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """S7."""
    error = ValidationError.from_exception_data(
        "Settings",
        [{"type": "value_error", "loc": (), "input": "x", "ctx": {"error": ValueError("bad")}}],
    )

    def refuse() -> Settings:
        raise error

    monkeypatch.setattr(cli, "get_settings", refuse)

    result = _run("docs")

    assert result.exit_code == 11
    assert _text(result) == [
        "Configuration error: a value in the environment or a .env file is invalid: bad",
        "-> Find it with `gflow config list --show-origin`, then fix or unset it.",
        DOCS,
    ]
    assert "config unset" not in result.stderr


@pytest.mark.parametrize(
    "flags", [("--json",), ("-o", "json"), ("--output=json",), ("--output", "JSON")]
)
def test_json_prints_one_problem_details_object(
    files: tuple[Path, Path], flags: tuple[str, ...]
) -> None:
    """S8: stdout holds the JSON error alone; the structured log goes to stderr."""
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    result = _run("capabilities", *flags)

    assert result.exit_code == 11
    error = json.loads(result.stdout)["error"]
    assert {k: error[k] for k in ("type", "title", "detail", "key", "origin")} == {
        "type": "https://gflow-cli.dev/errors/configuration",
        "title": "Configuration error",
        "detail": f"GFLOW_CLI_MAX_CREDITS=-1 in {files[1]}: {REASON}",
        "key": "GFLOW_CLI_MAX_CREDITS",
        "origin": str(files[1]),
    }
    assert error["remediation_hint"] == "gflow config unset GFLOW_CLI_MAX_CREDITS --local"
    assert error["docs"] == "gflow docs configuration"
    assert error["exit_code"] == 11
    assert "Configuration error:" not in result.stderr


def test_json_from_the_environment_names_env_as_the_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "-1")

    error = json.loads(_run("capabilities", "--json").stdout)["error"]

    assert error["origin"] == "env"
    assert error["remediation_hint"] == "unset GFLOW_CLI_MAX_CREDITS in your shell environment"


@pytest.mark.parametrize(
    ("args", "as_json"),
    [
        (("models", "--json", "show", "narwhal"), True),
        (("models", "-o", "json", "show", "narwhal"), True),
        (("models", "--json", "show", "narwhal", "-o", "id"), False),
    ],
)
def test_a_format_inherited_from_the_group_selects_the_json_error(
    files: tuple[Path, Path], args: tuple[str, ...], as_json: bool
) -> None:
    """`models show` inherits its group's format; a leaf's own choice still wins."""
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    result = _run(*args)

    assert result.exit_code == 11
    assert (result.stdout != "") is as_json, result.stdout


def test_json_on_a_command_without_json_output_prints_text(files: tuple[Path, Path]) -> None:
    """Only a command that offers ``--json`` gets the JSON error; Click's parser decides."""
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    result = _run("mcp", "run", "--json")

    assert result.stdout == ""
    assert "Configuration error:" in result.stderr


@pytest.mark.parametrize("args", [("--json",), ()])
def test_credentialed_proxy_is_masked_on_every_stream(
    files: tuple[Path, Path], args: tuple[str, ...]
) -> None:
    """S5: the adversarial case — the raw value is on no stream, exit 11 included."""
    files[1].write_text(f"GFLOW_CLI_BROWSER_PROXY={PROXY}\n", encoding="utf-8")

    result = _run("capabilities", *args)

    assert result.exit_code == 11
    assert PROXY_SECRET not in result.stdout
    assert PROXY_SECRET not in result.stderr
    shown = "GFLOW_CLI_BROWSER_PROXY=••••"
    text = json.loads(result.stdout)["error"]["detail"] if args else result.stderr
    assert shown in text


@pytest.mark.parametrize("command", [("mcp", "run"), ("serve",)])
def test_servers_print_the_error_on_stderr_only(
    files: tuple[Path, Path], command: tuple[str, ...]
) -> None:
    """S9: stdout is the MCP stdio channel, so it stays empty."""
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    result = _run(*command)

    assert result.exit_code == 11
    assert result.stdout == ""
    assert "gflow config unset GFLOW_CLI_MAX_CREDITS --local" in result.stderr


def test_config_still_runs_to_repair_the_value(files: tuple[Path, Path]) -> None:
    """S10."""
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    assert _run("config", "unset", "GFLOW_CLI_MAX_CREDITS", "--local").exit_code == 0
    assert _run("docs").exit_code == 0


def _field_error(field: str) -> ValidationError:
    return ValidationError.from_exception_data(
        "Settings",
        [{"type": "greater_than_equal", "loc": (field,), "input": -1, "ctx": {"ge": 0}}],
    )


@pytest.mark.parametrize("unreadable", [False, True])
def test_a_field_no_source_holds_names_the_key_and_points_at_list(
    monkeypatch: pytest.MonkeyPatch, unreadable: bool
) -> None:
    """A field no source holds, or a file it cannot read: no repair guess."""
    error = _field_error("max_credits")

    def refuse() -> Settings:
        raise error

    monkeypatch.setattr(cli, "get_settings", refuse)
    if unreadable:
        from gflow_cli.services import config_store

        def broken() -> None:
            raise OSError("denied")

        monkeypatch.setattr(config_store, "_sources", broken)

    result = _run("docs")

    assert result.exit_code == 11
    assert _text(result) == [
        "Configuration error: GFLOW_CLI_MAX_CREDITS: Input should be greater than or equal to 0",
        "-> Find it with `gflow config list --show-origin`, then fix or unset it.",
        DOCS,
    ]


URL_SECRET = "TOK99"


@pytest.mark.parametrize("password", ["tok" + URL_SECRET, "tok@" + URL_SECRET])
@pytest.mark.parametrize("args", [("docs",), ("capabilities", "--json")])
def test_url_credentials_in_a_key_not_marked_sensitive_are_removed(
    files: tuple[Path, Path], args: tuple[str, ...], password: str
) -> None:
    """Review finding: a ``user:pass@`` URL is a credential in any key, '@' in it included."""
    url = f"https://bob:{password}@api.example.com/v1"
    files[0].write_text(f"GFLOW_CLI_LLM_BASE_URL={url}\n", encoding="utf-8")

    result = _run(*args)

    assert result.exit_code == 11
    assert URL_SECRET not in result.stdout + result.stderr
    shown = "GFLOW_CLI_LLM_BASE_URL=https://••••@api.example.com/v1"
    assert shown in (json.loads(result.stdout)["error"]["detail"] if args[1:] else result.stderr)


def test_error_event_names_the_whole_command(files: tuple[Path, Path]) -> None:
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    result = _run("mcp", "run")

    [event] = [line for line in result.stderr.splitlines() if "error_raised" in line]
    assert "mcp run" in event


def test_error_event_names_an_alias_by_its_command_as_telemetry_does(
    files: tuple[Path, Path],
) -> None:
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    result = _run("generations", "list")

    [event] = [line for line in result.stderr.splitlines() if "error_raised" in line]
    assert "data list" in event


def test_error_event_carries_a_fresh_correlation_id(files: tuple[Path, Path]) -> None:
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    ids = []
    for _ in range(2):
        [event] = [line for line in _run("docs").stderr.splitlines() if "error_raised" in line]
        assert "correlation_id" in event
        ids.append(event.split("correlation_id", 1)[1][:44])

    assert ids[0] != ids[1]


def test_json_for_a_field_no_source_holds_names_the_key_as_the_text_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = _field_error("max_credits")

    def refuse() -> Settings:
        raise error

    monkeypatch.setattr(cli, "get_settings", refuse)

    result = _run("capabilities", "--json")

    assert result.exit_code == 11
    payload = json.loads(result.stdout)["error"]
    assert payload["key"] == "GFLOW_CLI_MAX_CREDITS"
    assert payload["origin"] is None
    assert payload["detail"] == (
        "GFLOW_CLI_MAX_CREDITS: Input should be greater than or equal to 0"
    )
