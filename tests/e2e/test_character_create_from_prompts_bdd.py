"""E2E: generate a character from prompts on flow.google.com, CLI and MCP (#1587, #691).

Binds ``tests/features/character_create_from_prompts.feature``. Selected by
``-m e2e_character``; see ``docs/E2E_TESTING.md`` § BDD-bound e2e::

    GFLOW_CLI_E2E_RUN_CHARACTER=1 GFLOW_CLI_E2E_PROFILE=<profile> \\
        uv run pytest -m e2e_character tests/e2e/test_character_create_from_prompts_bdd.py -v

**Why an e2e.** Offline tests model the editor's ``C4BZMd`` / ``ogiZ0b`` / ``rzMKMb``
replies as measured. Only the real editor shows that the draft page's prompt still
creates the character, that the body chip routes the next generation into slot 1, and
that the character reads back with every field. The MCP twin is a separate surface: it
is called through an in-process MCP client, so its input schema and reply envelope are
exercised, with a face prompt alone and with both prompts.

**Flake policy.** Flow's bot check sometimes refuses a request as unusual activity
(``PUBLIC_ERROR_UNUSUAL_ACTIVITY``; ``charged: no`` before the portrait request,
``maybe`` after it, #2042, spending image quota only). Such a refusal, and only it, is
retried once in a fresh project, because the refused attempt may leave a half-made
character behind. Any other failure fails the scenario.

**Cost.** Image quota for five generated images (more on a retry), no credits. Every
run leaves throwaway projects (named ``e2e character from prompts``) and their
characters.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.mcp import character_tools  # noqa: F401  # registers the tool on the server

scenarios("../features/character_create_from_prompts.feature")

_RUN_ENV = "GFLOW_CLI_E2E_RUN_CHARACTER"
_FACE = "a calm studio portrait of a woman in her forties with short dark hair"
_BODY = "a long navy wool coat over a grey sweater, dark trousers, leather boots"
_UNUSUAL = "PUBLIC_ERROR_UNUSUAL_ACTIVITY"
_TIMEOUT_S = 900
_T = TypeVar("_T")


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Any]:
    if os.environ.get(_RUN_ENV, "").strip() != "1":
        pytest.skip(f"set {_RUN_ENV}=1 to run the character e2e tests")
    return {"tmp": tmp_path}


def _gflow(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv, our own CLI
        [sys.executable, "-m", "gflow_cli", *args, "--profile", env["GFLOW_CLI_PROFILE"], "--json"],
        # INFO so the prompt_formatted event reaches stderr (the default level is WARNING).
        env={**env, "GFLOW_CLI_LOG_LEVEL": "INFO"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_TIMEOUT_S,
        check=False,
    )


def _ok(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    return json.loads(proc.stdout)


def _list(env: dict[str, str], project: str) -> list[dict[str, Any]]:
    return _ok(_gflow(env, "character", "list", "--project", project))["characters"]


def _new_project(world: dict[str, Any], env: dict[str, str]) -> None:
    payload = _ok(_gflow(env, "project", "create", "--name", "e2e character from prompts"))
    world["project"] = str(payload["project_id"])


def _bot_check_refusal(error: dict[str, Any]) -> bool:
    # Quota only, no credits: after the portrait request it reads "maybe" (#2042).
    return _UNUSUAL in str(error.get("detail", "")) and error.get("charged") in ("no", "maybe")


def _cli_refused_by_bot_check(proc: subprocess.CompletedProcess[str]) -> bool:
    if proc.returncode == 0:
        return False
    try:
        error = json.loads(proc.stdout)["error"]
    except (ValueError, KeyError, TypeError):
        return False
    return _bot_check_refusal(error)


def _assert_prompt_formatted(logs: str) -> None:
    assert "ui_automation.prompt_formatted" in logs, logs[-2000:]
    assert "ui_automation.format_button_not_found" not in logs, logs[-2000:]
    assert "ui_automation.format_not_observed" not in logs, logs[-2000:]


def _mcp_refused_by_bot_check(result: dict[str, Any]) -> bool:
    error = result.get("error")
    return (
        result.get("status") == "error"
        and isinstance(error, dict)
        and _bot_check_refusal(
            error  # pyright: ignore[reportUnknownArgumentType]
        )
    )


def _once_more_on_bot_refusal(
    world: dict[str, Any],
    env: dict[str, str],
    attempt: Callable[[], _T],
    refused: Callable[[_T], bool],
) -> _T:
    """Run ``attempt``; on a bot-check refusal only (image quota, no credits), retry once in
    a new project."""
    outcome = attempt()
    if refused(outcome):
        _new_project(world, env)
        outcome = attempt()
    return outcome


@given("a throwaway project")
def _project(world: dict[str, Any], e2e_env: dict[str, str]) -> None:
    _new_project(world, e2e_env)


@when(
    parsers.parse(
        'the CLI generates "{name}" from a face prompt and a body prompt with voice "{voice}" '
        'and personality "{pers}" with format_prompt and locale pt-BR'
    )
)
def _cli_create(
    world: dict[str, Any], e2e_env: dict[str, str], name: str, voice: str, pers: str
) -> None:
    def attempt() -> subprocess.CompletedProcess[str]:
        return _gflow(
            e2e_env,
            "character",
            "create",
            "--project",
            world["project"],
            "--name",
            name,
            "--face-prompt",
            _FACE,
            "--body-prompt",
            _BODY,
            "--voice",
            voice,
            "--personality",
            pers,
            "--format-prompt",
            "--locale",
            "pt-BR",
        )

    proc = _once_more_on_bot_refusal(world, e2e_env, attempt, _cli_refused_by_bot_check)
    _assert_prompt_formatted(proc.stderr)
    world["proc"] = proc


async def _call_tool(arguments: dict[str, Any]) -> dict[str, Any]:
    """Call ``gflow_character_create`` through a real MCP client, as an agent would."""
    from mcp import Client

    from gflow_cli.mcp.server import server

    async with Client(server, mode="2026-07-28") as client:
        result = await asyncio.wait_for(
            client.call_tool("gflow_character_create", arguments), timeout=_TIMEOUT_S
        )
    assert result.structured_content is not None, result
    payload = dict(result.structured_content)
    assert result.is_error is (payload.get("status") == "error"), (result.is_error, payload)
    return payload


@when(
    parsers.parse(
        'the MCP create tool generates "{name}" from {source} with voice "{voice}" '
        'and personality "{pers}" with format_prompt and locale pt-BR'
    )
)
def _mcp_create(
    world: dict[str, Any],
    e2e_env: dict[str, str],
    e2e_profile_dir: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    source: str,
    voice: str,
    pers: str,
) -> None:
    del e2e_profile_dir  # selects the real authenticated gflow home
    prompts = {
        "a face prompt": {"face_prompt": _FACE},
        "a face prompt and a body prompt": {"face_prompt": _FACE, "body_prompt": _BODY},
    }[source]

    def attempt() -> dict[str, Any]:
        arguments = {
            "project": world["project"],
            "name": name,
            **prompts,
            "voice": voice,
            "personality": pers,
            "format_prompt": True,
            "locale": "pt-BR",
            "profile": e2e_env["GFLOW_CLI_PROFILE"],
        }
        return asyncio.run(_call_tool(arguments))

    world["mcp"] = _once_more_on_bot_refusal(world, e2e_env, attempt, _mcp_refused_by_bot_check)
    captured = capsys.readouterr()
    _assert_prompt_formatted(captured.out + captured.err)


@when(parsers.parse('the CLI generates "{name}" from a face prompt with --model nanopro'))
def _cli_refused(world: dict[str, Any], e2e_env: dict[str, str], name: str) -> None:
    world["proc"] = _gflow(
        e2e_env,
        "character",
        "create",
        "--project",
        world["project"],
        "--name",
        name,
        "--face-prompt",
        _FACE,
        "--model",
        "nanopro",
    )


@then(parsers.parse("the command returns {n:d} images"))
def _succeeds(world: dict[str, Any], n: int) -> None:
    payload = _ok(world["proc"])
    assert len(payload["character"]["workflow_ids"]) == n, payload


@then("the catalog records a model for the generated character images")
def _records_model(world: dict[str, Any], e2e_env: dict[str, str]) -> None:
    payload = _ok(world["proc"])
    media_ids = [mid for mid in payload["character"]["primary_media_ids"] if mid]
    assert media_ids, payload
    proc = _gflow(e2e_env, "data", "list", "images", "--limit", "50")
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    # `data list --json` prints one JSON object per line.
    listed = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    by_media = {img["media_id"]: img for img in listed if img.get("media_id")}
    for mid in media_ids:
        assert mid in by_media, (mid, listed)
        assert isinstance(by_media[mid].get("model"), str) and by_media[mid]["model"], by_media[mid]
    usage = _ok(_gflow(e2e_env, "data", "usage"))
    assert usage["windows"], usage


@then(parsers.re(r"the tool returns (?P<n>\d+) images?"), converters={"n": int})
def _tool_succeeds(world: dict[str, Any], n: int) -> None:
    result = world["mcp"]
    assert result["status"] == "ok", result
    assert len(result["character"]["workflow_ids"]) == n, result


@then(
    parsers.re(
        r'listing the project shows "(?P<name>[^"]+)" with voice "(?P<voice>[^"]+)", '
        r'(?P<n>\d+) images? and personality "(?P<pers>[^"]+)"'
    ),
    converters={"n": int},
)
def _listed(
    world: dict[str, Any],
    e2e_env: dict[str, str],
    name: str,
    voice: str,
    n: int,
    pers: str,
) -> None:
    # Reads lag writes, so the listing is polled (never the create) for a bounded window.
    want = (voice, n, pers)
    deadline = time.monotonic() + 90
    while True:
        characters = _list(e2e_env, world["project"])
        matches = [c for c in characters if c["display_name"] == name]
        got = [(c["voice"], len(c["workflow_ids"]), c["personality"]) for c in matches]
        if got == [want] or time.monotonic() >= deadline:
            break
        time.sleep(10)
    assert len(matches) == 1, characters
    assert got == [want], characters


@then("it exits 36 and the project holds no character")
def _refused(world: dict[str, Any], e2e_env: dict[str, str]) -> None:
    proc = world["proc"]
    assert proc.returncode == 36, proc.stdout[-2000:] + proc.stderr[-2000:]
    assert json.loads(proc.stdout)["error"]["charged"] == "no"
    assert _list(e2e_env, world["project"]) == []
