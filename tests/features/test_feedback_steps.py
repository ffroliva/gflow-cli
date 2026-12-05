"""Offline BDD coverage for ``gflow feedback`` and ``gflow_feedback`` (#1803)."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import shlex
import socket
import subprocess
import sys
import webbrowser
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

import pytest
import structlog
from click.testing import CliRunner
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli import diagnostics, telemetry
from gflow_cli.cli import main
from gflow_cli.config import Settings, reset_settings
from gflow_cli.diagnostics import IncidentRecorder
from gflow_cli.errors import UiSelectorDriftError
from gflow_cli.mcp.feedback_tools import gflow_feedback
from gflow_cli.services import incident_reader
from gflow_cli.services.config_keys import is_gflow_key

scenarios("feedback.feature")

PROMPT = "a red fox walking through deep snow at dawn"
PROJECT_ID = "9f0c1d2e-3b4a-4c5d-8e7f-001122334455"
SECRETS = (
    "ya29.AbC123secretToken",
    "SAPISID=xyzCookieValue",
    "alice@example.com",
    "C:\\Users\\alice\\clip.png",
    "/home/bob/clip.png",
    PROMPT,
    PROJECT_ID,
    "CAMaJDk5ZmMtbWVkaWEtaWQ",
    "@Maria",
)
LEAK_PROBES = (*SECRETS, "alice", "bob", "Maria", "fox", "Users")


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """An empty gflow home with the gflow environment scrubbed."""
    for name in list(os.environ):
        if is_gflow_key(name):
            monkeypatch.delenv(name)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_UPDATE_CHECK", "0")
    monkeypatch.setenv("GFLOW_CLI_TELEMETRY", "0")
    reset_settings()
    # Tripwires record before raising: a best-effort ``except Exception`` could swallow the
    # raise, so every command and tool call below also asserts this list is empty.
    yield {"home": home, "tmp": tmp_path, "blocked": []}
    reset_settings()


def _capture(home: Path, command_line: str) -> None:
    """Stage a bundle through the real recorder, as a failed CLI command would."""
    line = command_line.replace("<secret>", shlex.quote(PROMPT)).replace("<project>", PROJECT_ID)
    argv = shlex.split(line)
    leaf = " ".join(arg for arg in argv[:2] if not arg.startswith("-"))
    flags = tuple(telemetry.leaf_and_flags(main, argv)[1])

    async def stage() -> None:
        token = diagnostics.CLI_FLAGS.set(flags)
        run = telemetry.begin_run()
        structlog.contextvars.bind_contextvars(cli_command=leaf)
        try:
            rec = IncidentRecorder(Settings(home=home))  # type: ignore[call-arg]
            telemetry.note_host("migrated")
            exc = UiSelectorDriftError(" ".join(SECRETS))
            try:
                raise exc from RuntimeError(" ".join(SECRETS))
            except UiSelectorDriftError as raised:
                await rec.capture_failure(raised, page=None, phase="video_generation")
            await rec.finalize_all(close_ok=True)
        finally:
            structlog.contextvars.unbind_contextvars("cli_command")
            telemetry.end_run(run)
            diagnostics.CLI_FLAGS.reset(token)

    asyncio.run(stage())
    assert list((home / "incidents").glob("*/*/manifest.json")), "no bundle was staged"


@given(
    parsers.parse(
        'an incident captured from a failure whose text holds secrets, after "{command_line}"'
    )
)
def seeded_incident(case: dict[str, Any], command_line: str) -> None:
    _capture(case["home"], command_line)


@given("an empty gflow home")
def empty_home(case: dict[str, Any]) -> None:
    assert not (case["home"] / "incidents").exists()


@given(parsers.parse('the newest manifest has an extra key "{key}" and the command "{command}"'))
def tampered_manifest(case: dict[str, Any], key: str, command: str) -> None:
    _capture(case["home"], "video t2v --json")
    (path,) = (case["home"] / "incidents").glob("*/*/manifest.json")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest[key] = "tampered-secret"
    manifest["command"] = command
    path.write_text(json.dumps(manifest), encoding="utf-8")


@given("network connections, subprocesses and the web browser are forbidden")
def forbid_side_channels(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect
    blocked: list[str] = case["blocked"]

    def loopback_only(self: socket.socket, address: Any) -> None:
        # asyncio's Windows event loop pairs two loopback sockets; nothing else may connect.
        if not (isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1")):
            blocked.append(f"network connection attempted: {address!r}")
            raise AssertionError(blocked[-1])
        real_connect(self, address)

    def forbidden(*_args: object, **_kwargs: object) -> Any:
        blocked.append("a forbidden side channel was used")
        raise AssertionError(blocked[-1])

    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    monkeypatch.setattr(webbrowser, "open", forbidden)
    if sys.platform == "win32":
        monkeypatch.setattr(os, "startfile", forbidden)


@given("the filesystem must not be read")
def forbid_reads(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    blocked: list[str] = case["blocked"]

    def forbidden(*_args: object, **_kwargs: object) -> Any:
        blocked.append("the incidents folder was read")
        raise AssertionError(blocked[-1])

    monkeypatch.setattr(incident_reader, "_bundles", forbidden)
    monkeypatch.setattr(incident_reader, "_is_reparse_point", forbidden)


@given("the incidents folder is a link to another folder holding a bundle")
def linked_incidents(case: dict[str, Any]) -> None:
    elsewhere = case["tmp"] / "elsewhere"
    elsewhere.mkdir()
    _capture(elsewhere, "video t2v --json")
    link, target = case["home"] / "incidents", elsewhere / "incidents"
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@when(parsers.parse('I run "{command}"'))
def run_command(case: dict[str, Any], command: str) -> None:
    argv = command.split()[1:]  # a plain split keeps a backslash in an id literal
    case["result"] = CliRunner().invoke(main, argv, catch_exceptions=False)
    assert not case["blocked"]


@when("an agent calls gflow_feedback with no arguments")
def call_tool(case: dict[str, Any]) -> None:
    case["tool"] = asyncio.run(gflow_feedback())
    assert not case["blocked"]


@when(parsers.parse('an agent calls gflow_feedback with the incident id "{incident_id}"'))
def call_tool_with_id(case: dict[str, Any], incident_id: str) -> None:
    case["tool"] = asyncio.run(gflow_feedback(incident_id=incident_id))
    assert not case["blocked"]


@then(parsers.parse("the exit code is {code:d}"))
def exit_code(case: dict[str, Any], code: int) -> None:
    result = case["result"]
    assert result.exit_code == code, result.output


def _draft_text(case: dict[str, Any]) -> str:
    """Everything a user could share: the output, or the tool reply, with the URL decoded."""
    text = json.dumps(case["tool"]) if "tool" in case else case["result"].output
    return text + "\n" + unquote_plus(text)


@then("the draft holds none of the seeded secrets")
def no_secrets(case: dict[str, Any]) -> None:
    text = _draft_text(case)
    for probe in LEAK_PROBES:
        assert probe not in text, probe
        assert json.dumps(probe)[1:-1] not in text, probe


@then("the draft lists the version, OS, Python, command, flags, exit code, problem type and host")
def lists_fields(case: dict[str, Any]) -> None:
    output = case["result"].output
    for expected in (
        "- gflow-cli: ",
        "- Python: ",
        "- OS: ",
        "`video t2v` with flags `--project`, `--json`",
        "UiSelectorDriftError",
        "exit code 23",
        "https://gflow-cli.dev/errors/",
        "Flow host: flow",
    ):
        assert expected in output, expected
    assert "unknown" not in output.split("## Environment")[1].split("## Failure")[0]


@then("the output ends with an issues/new URL")
def ends_with_url(case: dict[str, Any]) -> None:
    last = case["result"].output.strip().splitlines()[-1]
    assert last.startswith(
        "https://github.com/ffroliva/gflow-cli/issues/new?template=bug_report.yml&title="
    )


@then("the JSON document has a title, a body and a url")
def json_draft(case: dict[str, Any]) -> None:
    doc = json.loads(case["result"].stdout)
    assert doc["status"] == "ok"
    assert {"title", "body", "url"} <= set(doc)


@then(parsers.parse('the output does not contain "{text}"'))
def output_lacks(case: dict[str, Any], text: str) -> None:
    assert text not in unquote_plus(case["result"].output)


@then(parsers.parse('the output contains "{text}"'))
def output_has(case: dict[str, Any], text: str) -> None:
    assert text in case["result"].output


@then(parsers.parse('the JSON body names the command "{command}"'))
def json_command(case: dict[str, Any], command: str) -> None:
    body = json.loads(case["result"].stdout)["body"]
    assert f"- Command: `{command}`" in body


@then("it receives exactly title, body and url besides the status")
def tool_shape(case: dict[str, Any]) -> None:
    reply = case["tool"]
    assert reply["status"] == "ok"
    assert set(reply) == {"status", "title", "body", "url"}
    assert str(case["home"]) not in json.dumps(reply)


@then("the tool has no parameter that files an issue")
def tool_params() -> None:
    assert list(inspect.signature(gflow_feedback).parameters) == ["incident_id"]


@then("the tool returns a bad-parameter error")
def tool_bad_param(case: dict[str, Any]) -> None:
    error = case["tool"]["error"]
    assert error["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert error["status"] == 400
