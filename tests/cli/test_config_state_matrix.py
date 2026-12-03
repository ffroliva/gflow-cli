"""The ``gflow config`` state matrix (#1735 items 1 and 4): one row per way a key can be supplied.

Each row pins text ``get`` (stdout, stderr note, exit), ``get --json`` and the key's line in
``list`` with the count line. The rows are the table in
``docs/superpowers/plans/2026-12-03-gflow-config-follow-ups/SCENARIO.md``.
"""

from __future__ import annotations

import inspect
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from click.testing import CliRunner as _CliRunner
from click.testing import Result

from gflow_cli.cli import main
from gflow_cli.config import DEFAULT_LLM_BASE_URL, reset_settings
from gflow_cli.services.config_keys import is_gflow_key
from gflow_cli.services.config_store import canonical_count

SECRET = "sk-test-1234567890abcd"
#: The fixture's own environment keys: GFLOW_CLI_HOME and GFLOW_CLI_UPDATE_CHECK.
BASELINE_SET = 2
_ALL = "(gflow config list --all)"


@dataclass(frozen=True)
class Row:
    key: str
    stdout: str | None  # None: nothing on stdout
    exit: int
    state: str | None
    value: str | None
    effective: str | None
    origin: str | None
    note: str | None = None
    list_line: str | None = None  # None: the key has no line in `list`
    added: int = 0  # keys this row sets, beyond the fixture's
    unknown: int = 0
    env: dict[str, str] = field(default_factory=lambda: {})
    local: str = ""
    home: str = ""


ROWS: dict[str, Row] = {
    "1-env": Row(
        "GFLOW_CLI_LOG_LEVEL",
        "DEBUG",
        0,
        "set",
        "DEBUG",
        "DEBUG",
        "env",
        list_line="GFLOW_CLI_LOG_LEVEL=DEBUG",
        added=1,
        env={"GFLOW_CLI_LOG_LEVEL": "DEBUG"},
    ),
    "2-local": Row(
        "GFLOW_CLI_LOG_LEVEL",
        "DEBUG",
        0,
        "set",
        "DEBUG",
        "DEBUG",
        "./.env",
        list_line="GFLOW_CLI_LOG_LEVEL=DEBUG",
        added=1,
        local="GFLOW_CLI_LOG_LEVEL=DEBUG",
    ),
    "3-home": Row(
        "GFLOW_CLI_LOG_LEVEL",
        "DEBUG",
        0,
        "set",
        "DEBUG",
        "DEBUG",
        "<home>/.env",
        list_line="GFLOW_CLI_LOG_LEVEL=DEBUG",
        added=1,
        home="GFLOW_CLI_LOG_LEVEL=DEBUG",
    ),
    "4-default": Row("GFLOW_CLI_BROWSER_VISIBILITY", "auto", 0, "unset", None, "auto", "default"),
    "4-ui-mode-default": Row("GFLOW_CLI_UI_MODE", "auto", 0, "unset", None, "auto", "default"),
    "5-nothing": Row("GFLOW_CLI_BROWSER_PROXY", None, 1, "unset", None, None, "default"),
    "6-alias-drives": Row(
        "GFLOW_CLI_BROWSER_VISIBILITY",
        "headless",
        0,
        "set",
        None,
        "headless",
        "./.env",
        note="set by the deprecated GFLOW_CLI_HEADLESS=true",
        list_line="GFLOW_CLI_BROWSER_VISIBILITY=headless   (from GFLOW_CLI_HEADLESS)",
        added=2,
        local="GFLOW_CLI_HEADLESS=true",
    ),
    "6a-the-alias": Row(
        "GFLOW_CLI_HEADLESS",
        "true",
        0,
        "set",
        "true",
        "true",
        "./.env",
        note="deprecated; applies as GFLOW_CLI_BROWSER_VISIBILITY=headless",
        list_line="GFLOW_CLI_HEADLESS=true",
        added=2,
        local="GFLOW_CLI_HEADLESS=true",
    ),
    "6d-deprecated-refused": Row(
        "GFLOW_CLI_FORCE_AGENT_UI",
        None,
        1,
        "set",
        "maybe",
        None,
        "./.env",
        note="'maybe' is invalid, so other commands stop with exit 11: "
        "Input should be a valid boolean, unable to interpret input",
        list_line="GFLOW_CLI_FORCE_AGENT_UI=maybe",
        added=1,
        local="GFLOW_CLI_FORCE_AGENT_UI=maybe",
    ),
    "6e-headless-any-text": Row(  # Settings reads HEADLESS as truthy or not: never refused
        "GFLOW_CLI_HEADLESS",
        "maybe",
        0,
        "set",
        "maybe",
        "maybe",
        "./.env",
        note="deprecated; applies as GFLOW_CLI_BROWSER_VISIBILITY=auto",
        list_line="GFLOW_CLI_HEADLESS=maybe",
        added=2,
        local="GFLOW_CLI_HEADLESS=maybe",
    ),
    "6b-alias-and-canonical": Row(
        "GFLOW_CLI_HEADLESS",
        "true",
        0,
        "set",
        "true",
        "true",
        "./.env",
        note="deprecated; no effect: GFLOW_CLI_BROWSER_VISIBILITY is set",
        list_line="GFLOW_CLI_HEADLESS=true",
        added=2,
        local="GFLOW_CLI_HEADLESS=true\nGFLOW_CLI_BROWSER_VISIBILITY=headed",
    ),
    "6c-alias-false": Row(
        "GFLOW_CLI_BROWSER_VISIBILITY",
        "auto",
        0,
        "set",
        None,
        "auto",
        "./.env",
        note="set by the deprecated GFLOW_CLI_HEADLESS=false",
        list_line="GFLOW_CLI_BROWSER_VISIBILITY=auto   (from GFLOW_CLI_HEADLESS)",
        added=2,
        local="GFLOW_CLI_HEADLESS=false",
    ),
    "6d-false-alias-drives-nothing": Row(
        "GFLOW_CLI_UI_MODE",
        "auto",
        0,
        "unset",
        None,
        "auto",
        "default",
        added=1,
        local="GFLOW_CLI_PREFER_CLASSIC=false",
    ),
    "6d-the-false-alias": Row(
        "GFLOW_CLI_PREFER_CLASSIC",
        "false",
        0,
        "set",
        "false",
        "false",
        "./.env",
        note="deprecated; no effect",
        list_line="GFLOW_CLI_PREFER_CLASSIC=false",
        added=1,
        local="GFLOW_CLI_PREFER_CLASSIC=false",
    ),
    "6e-two-aliases": Row(
        "GFLOW_CLI_UI_MODE",
        "classic",
        0,
        "set",
        None,
        "classic",
        "./.env",
        note="set by the deprecated GFLOW_CLI_PREFER_CLASSIC=true",
        list_line="GFLOW_CLI_UI_MODE=classic   (from GFLOW_CLI_PREFER_CLASSIC)",
        added=3,
        local="GFLOW_CLI_PREFER_CLASSIC=true\nGFLOW_CLI_FORCE_AGENT_UI=true",
    ),
    "6e-the-losing-alias": Row(
        "GFLOW_CLI_FORCE_AGENT_UI",
        "true",
        0,
        "set",
        "true",
        "true",
        "./.env",
        note="deprecated; no effect",
        list_line="GFLOW_CLI_FORCE_AGENT_UI=true",
        added=3,
        local="GFLOW_CLI_PREFER_CLASSIC=true\nGFLOW_CLI_FORCE_AGENT_UI=true",
    ),
    "6f-alias-in-env-canonical-in-file": Row(
        "GFLOW_CLI_BROWSER_VISIBILITY",
        "headed",
        0,
        "set",
        "headed",
        "headed",
        "<home>/.env",
        list_line="GFLOW_CLI_BROWSER_VISIBILITY=headed",
        added=2,
        env={"GFLOW_CLI_HEADLESS": "true"},
        home="GFLOW_CLI_BROWSER_VISIBILITY=headed",
    ),
    "7-empty-means-default": Row(
        "GFLOW_CLI_LLM_BASE_URL",
        DEFAULT_LLM_BASE_URL,
        0,
        "set",
        "",
        DEFAULT_LLM_BASE_URL,
        "./.env",
        note="empty; the default applies",
        list_line="GFLOW_CLI_LLM_BASE_URL=",
        added=1,
        local="GFLOW_CLI_LLM_BASE_URL=",
    ),
    "7a-empty-no-default": Row(
        "GFLOW_CLI_BROWSER_PROXY",
        None,
        1,
        "set",
        "",
        None,
        "./.env",
        note="empty; no value applies",
        list_line="GFLOW_CLI_BROWSER_PROXY=",
        added=1,
        local="GFLOW_CLI_BROWSER_PROXY=",
    ),
    "7b-empty-kept": Row(
        "GFLOW_CLI_LLM_MODEL",
        "",
        0,
        "set",
        "",
        "",
        "./.env",
        list_line="GFLOW_CLI_LLM_MODEL=",
        added=1,
        local="GFLOW_CLI_LLM_MODEL=",
    ),
    "8-profile-env": Row(
        "GFLOW_CLI_PROFILE",
        "work",
        0,
        "set",
        "work",
        "work",
        "env",
        list_line="GFLOW_CLI_PROFILE=work",
        added=1,
        env={"GFLOW_CLI_PROFILE": "work"},
    ),
    "8b-no-profile": Row("GFLOW_CLI_PROFILE", None, 1, "unset", None, None, "default"),
    "9-telemetry-default": Row("GFLOW_CLI_TELEMETRY", "on", 0, "unset", None, "on", "default"),
    "9a-telemetry-off": Row(
        "GFLOW_CLI_TELEMETRY",
        "off",
        0,
        "set",
        "off",
        "off",
        "env",
        list_line="GFLOW_CLI_TELEMETRY=off",
        added=1,
        env={"GFLOW_CLI_TELEMETRY": "0"},
    ),
    "11-env-only-in-a-file": Row(
        "GFLOW_CLI_PROJECT_NAME",
        None,
        1,
        "unset",
        None,
        None,
        "default",
        note="no effect from a file: environment-only",
        local="GFLOW_CLI_PROJECT_NAME=x",
    ),
    "12-sensitive": Row(
        "GFLOW_CLI_LLM_API_KEY",
        "••••abcd",
        0,
        "set",
        "••••abcd",
        "••••abcd",
        "./.env",
        list_line="GFLOW_CLI_LLM_API_KEY=••••abcd",
        added=1,
        local=f"GFLOW_CLI_LLM_API_KEY={SECRET}",
    ),
}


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
    return CliRunner().invoke(main, ["config", *args])


def _count_line(set_keys: int, unknown: int, *, hint: bool = True) -> str:
    defaults = canonical_count() - set_keys
    keys = "key" if set_keys == 1 else "keys"
    use = "key uses its default" if defaults == 1 else "keys use their defaults"
    line = f"{set_keys} {keys} set, {unknown} unknown; {defaults} {use}"
    return f"{line} {_ALL}" if hint else line


@pytest.fixture(params=list(ROWS), ids=list(ROWS))
def row(
    request: pytest.FixtureRequest,
    files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> Row:
    spec = ROWS[request.param]
    for name, value in spec.env.items():
        monkeypatch.setenv(name, value)
    home_env, local_env = files
    if spec.home:
        home_env.write_text(spec.home + "\n", encoding="utf-8")
    if spec.local:
        local_env.write_text(spec.local + "\n", encoding="utf-8")
    return spec


def test_text_get(row: Row) -> None:
    result = _run("get", row.key)

    assert result.exit_code == row.exit, result.output
    assert result.stdout == ("" if row.stdout is None else row.stdout + "\n")
    assert result.stderr == ("" if row.note is None else f"note: {row.note}\n")
    assert SECRET not in result.output


def test_json_get(row: Row, files: tuple[Path, Path]) -> None:
    result = _run("get", row.key, "--json")

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert {k: data[k] for k in ("key", "state", "value", "effective", "origin", "note")} == {
        "key": row.key,
        "state": row.state,
        "value": row.value,
        "effective": row.effective,
        "origin": row.origin,
        "note": row.note,
    }
    expected_path = {"./.env": files[1], "<home>/.env": files[0]}.get(row.origin or "")
    assert data["path"] == (None if expected_path is None else str(expected_path))
    assert SECRET not in result.output


def test_list_line_and_count(row: Row) -> None:
    result = _run("list")

    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    own = [line for line in lines if line.startswith(f"{row.key}=")]
    assert own == ([] if row.list_line is None else [row.list_line])
    assert lines[-1] == _count_line(BASELINE_SET + row.added, row.unknown)
    assert SECRET not in result.output


def test_unknown_key_row(files: tuple[Path, Path]) -> None:
    """Row 10: an unknown key is refused by get, listed by name, and counted."""
    files[1].write_text("GFLOW_CLI_OLD_THING=1\n", encoding="utf-8")

    got = _run("get", "GFLOW_CLI_OLD_THING")
    listed = _run("list")

    assert got.exit_code == 2
    assert "unknown key GFLOW_CLI_OLD_THING" in got.output
    assert f"  GFLOW_CLI_OLD_THING\t{files[1]}" in listed.stdout.splitlines()
    assert listed.stdout.splitlines()[-1] == _count_line(BASELINE_SET, 1)


def test_count_line_with_all_drops_the_hint() -> None:
    result = _run("list", "--all")

    assert result.stdout.splitlines()[-1] == _count_line(BASELINE_SET, 0, hint=False)


def test_show_origin_with_nothing_applying_prints_nothing_and_exits_1() -> None:
    result = _run("get", "GFLOW_CLI_BROWSER_PROXY", "--show-origin")

    assert result.exit_code == 1
    assert result.stdout == ""


def test_show_origin_of_a_default_names_it() -> None:
    result = _run("get", "GFLOW_CLI_BROWSER_VISIBILITY", "--show-origin")

    assert result.exit_code == 0
    assert result.stdout == "default\tauto\n"
