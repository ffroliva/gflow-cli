"""`gflow_check_media`: the MCP twin of `gflow data media --check` (#897)."""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.config import reset_settings
from gflow_cli.errors import ConfigurationError
from gflow_cli.mcp import tools
from gflow_cli.mcp.media_check_tools import gflow_check_media
from gflow_cli.mcp.server import server
from gflow_cli.services.media_recovery import MediaCheck
from tests.fixtures.seeded_catalog import build_seeded_catalog


@pytest.fixture
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "catalog.db"
    store, _ = build_seeded_catalog(db)
    store.close()
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))
    reset_settings()
    return db


def test_media_check_tool_is_registered() -> None:
    assert "gflow_check_media" in server._tool_manager._tools  # pyright: ignore[reportPrivateUsage]


def test_the_tool_always_checks_and_has_no_check_flag_897() -> None:
    """Finding 5: for a tool named check_media the flag added nothing."""
    assert list(inspect.signature(gflow_check_media).parameters) == ["media_id", "profile"]


@pytest.mark.asyncio
async def test_status_is_the_envelope_and_state_is_flows_answer_897(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 5: `status` is the MCP envelope ("ok"), `state` the answer, and the rest
    matches the CLI's `--check -o json` keys exactly."""
    check = MediaCheck(
        media_id="vid-media-alice-0",
        profile_name="alice",
        project_id="proj-1",
        state="still_running",
        flow_status=2,
        workflow_id="wf-1",
        failure_message=None,
        local_state="pending",
        catalog_status="pending",
        local_files=(),
    )
    seen: list[dict[str, Any]] = []

    async def _fake(**kwargs: Any) -> MediaCheck:
        seen.append(kwargs)
        return check

    monkeypatch.setattr("gflow_cli.mcp.media_check_tools.check_media", _fake)

    result = await gflow_check_media(media_id="vid-media-alice-0", profile="alice")

    assert result == {"status": "ok", **check.as_dict()}
    assert result["state"] == "still_running"
    assert seen == [{"media_id": "vid-media-alice-0", "profile": "alice"}]


@pytest.mark.asyncio
async def test_the_check_waits_for_other_work_on_the_assets_profile_897(
    catalog: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No `profile` argument: the lock key is the profile the catalog row names."""
    started = asyncio.Event()

    async def _fake(**_: Any) -> MediaCheck:
        started.set()
        raise ConfigurationError(detail="stop here")

    monkeypatch.setattr("gflow_cli.mcp.media_check_tools.check_media", _fake)

    async with tools._profile_lock("alice"):  # pyright: ignore[reportPrivateUsage]
        call = asyncio.create_task(gflow_check_media(media_id="vid-media-alice-0"))
        done, _ = await asyncio.wait({call}, timeout=0.2)
        assert not done and not started.is_set()

    assert (await call)["status"] == "error"
    assert started.is_set()


@pytest.mark.asyncio
async def test_an_id_under_two_profiles_is_an_error_envelope_897(catalog: Path) -> None:
    """Finding 7: the shared ambiguity error survives `_guarded` with its reason."""
    from gflow_cli.data.store import DataStore

    with DataStore.open(catalog) as store:
        store.conn.execute(
            "INSERT INTO assets (id, profile_name, flow_project_id, flow_media_id, kind,"
            " status, created_at)"
            " VALUES ('dup', 'bob', 'flow-proj-bob-000', 'vid-media-alice-0', 'video',"
            " 'ready', '2026-09-17T00:00:00Z')"
        )
        store.conn.commit()

    result = await gflow_check_media(media_id="vid-media-alice-0")

    assert result["status"] == "error", result
    assert "multiple profiles" in str(result)


@pytest.mark.asyncio
async def test_an_unknown_id_is_an_error_envelope_not_a_state_897(catalog: Path) -> None:
    result = await gflow_check_media(media_id="unknown-media")

    assert result["status"] == "error", result
    assert "No local media record found" in str(result)


@pytest.mark.parametrize("media_id", ["img-media-alice-1-1", "vid-media-alice-0"])
def test_show_media_matches_the_cli_and_opens_no_session(
    catalog: Path, monkeypatch: pytest.MonkeyPatch, media_id: str
) -> None:
    """The twin of plain `gflow data media ID --json`: the catalog only, images included (#2237)."""
    import json

    from click.testing import CliRunner

    from gflow_cli.cli import main
    from gflow_cli.mcp.media_check_tools import gflow_show_media

    def _no_session(*_a: object, **_k: object) -> object:
        raise AssertionError("a catalog read must not take the profile lock")

    monkeypatch.setattr(tools, "_profile_lock", _no_session)
    shown = asyncio.run(gflow_show_media(media_id=media_id))
    cli = CliRunner().invoke(main, ["data", "media", media_id, "--json"])

    assert cli.exit_code == 0, cli.output
    assert shown == {"status": "ok", **json.loads(cli.output)}
    assert shown["prompt"] and shown["submitted_prompt"] == shown["prompt"]
    assert shown["tools"] == []


@pytest.mark.asyncio
async def test_show_media_reports_an_unknown_id(catalog: Path) -> None:
    from gflow_cli.mcp.media_check_tools import gflow_show_media

    result = await gflow_show_media(media_id="nope")
    assert result["status"] == "error"
