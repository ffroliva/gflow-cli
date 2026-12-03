"""E2E: ``--check`` answers from Flow's own record of a catalogued clip (#897).

Binds ``tests/features/data_media_check.feature``; see ``docs/E2E_TESTING.md``
§ BDD-bound e2e.

**Why an e2e.** The offline tests feed a scripted record. Only a real run shows that Flow's
clip route still serves the record, and how it answers for a clip in Flow's Trash.

**Cost.** Zero credits. The clip is the newest successful video of the profile in the real
local catalog; images are not eligible, because ``--check`` supports video only. The Trash
scenario hides that clip on Flow and restores it in teardown, also when a step fails.

Run with:
    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_data \
        -o faulthandler_timeout=0 tests/e2e/test_data_media_check_bdd.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.cli import main
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.queries import list_videos
from gflow_cli.mcp import media_check_tools
from gflow_cli.services.media_recovery import resolve_asset

scenarios("../features/data_media_check.feature")

# Read at import: the autouse `_isolate_settings` points every test at an empty catalog.
_REAL_DB_PATH = os.environ.get("GFLOW_CLI_DB_PATH")


def _cli_json(*args: str) -> dict[str, Any]:
    result = CliRunner().invoke(main, list(args))
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.fixture
def world(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[dict[str, Any]]:
    if _REAL_DB_PATH is None:
        monkeypatch.delenv("GFLOW_CLI_DB_PATH")
    else:
        monkeypatch.setenv("GFLOW_CLI_DB_PATH", _REAL_DB_PATH)
    out = tmp_path / "out"
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out))
    reset_settings()
    state: dict[str, Any] = {
        "profile": e2e_profile_dir.name.removeprefix("profile_"),
        "out": out,
        "needs_restore": False,
    }
    try:
        yield state
    finally:
        if state["needs_restore"]:
            media_id, profile = state["media_id"], state["profile"]
            hint = f"run: gflow media restore {media_id} --profile {profile}"
            result = CliRunner().invoke(
                main, ["media", "restore", media_id, "--profile", profile, "--json"]
            )
            assert result.exit_code == 0, f"RESTORE FAILED, {hint}\n{result.output}"
            restored = json.loads(result.stdout)
            assert (restored["status"], restored["archived"]) == ("restored", False), (
                f"RESTORE FAILED, {hint}\n{restored}"
            )


def _local_files(world: dict[str, Any]) -> list[str]:
    asset = resolve_asset(world["media_id"], profile=world["profile"], route="data.media")
    return sorted(str(local.path) for local in asset.local_files)


@given("the newest successful video of the e2e profile in the local catalog")
def _newest_video(world: dict[str, Any]) -> None:
    rows = list_videos(
        db_path=get_settings().resolved_db_path(), profile=world["profile"], limit=1000, offset=0
    )
    for row in rows:  # newest first
        if row.project_id and (row.status or "").endswith("_SUCCESSFUL"):
            world["media_id"] = row.media_id
            world["files_before"] = _local_files(world)
            return
    pytest.skip(f"no successful video in the local catalog of profile {world['profile']!r}")


@when('I check the clip with "gflow data media --check --json"')
def _cli_check(world: dict[str, Any]) -> None:
    world["cli"] = _cli_json(
        "data", "media", world["media_id"], "--check", "--json", "--profile", world["profile"]
    )


@when('I check the clip with MCP tool "gflow_check_media"')
def _mcp_check(world: dict[str, Any]) -> None:
    async def call() -> dict[str, Any]:
        return await media_check_tools.gflow_check_media(
            media_id=world["media_id"], profile=world["profile"]
        )

    world["mcp"] = asyncio.run(call())


@when('I move the clip to Flow\'s Trash with "gflow media trash --yes --json"')
def _trash(world: dict[str, Any]) -> None:
    # Set first: a trash that fails after Flow applied it must still be restored.
    world["needs_restore"] = True
    trashed = _cli_json(
        "media", "trash", world["media_id"], "--yes", "--json", "--profile", world["profile"]
    )
    assert (trashed["status"], trashed["archived"], trashed["charged"]) == ("trashed", True, "no")


def _assert_state(world: dict[str, Any], result: dict[str, Any], state: str) -> None:
    assert (result["media_id"], result["state"]) == (world["media_id"], state), result


@then(parsers.parse('the CLI check reports the clip as "{state}"'))
def _cli_state(world: dict[str, Any], state: str) -> None:
    _assert_state(world, world["cli"], state)


@then(parsers.parse('the MCP check reports the clip as "{state}"'))
def _mcp_state(world: dict[str, Any], state: str) -> None:
    assert world["mcp"].get("status") == "ok", world["mcp"]
    _assert_state(world, world["mcp"], state)


@then("both checks report the same state")
def _same_state(world: dict[str, Any]) -> None:
    for key in ("state", "flow_status", "local_state"):
        assert world["mcp"][key] == world["cli"][key], (key, world["cli"], world["mcp"])


@then("nothing was downloaded")
def _nothing_downloaded(world: dict[str, Any]) -> None:
    assert not [p for p in world["out"].rglob("*") if p.is_file()]
    assert _local_files(world) == world["files_before"]
