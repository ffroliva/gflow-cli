"""Local media status checks through MCP (#897)."""

from __future__ import annotations

from pathlib import Path

import pytest

from gflow_cli.config import reset_settings
from gflow_cli.data.models import AssetKind, AssetRecord, ProjectRecord
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.mcp.media_check_tools import gflow_check_media
from gflow_cli.mcp.server import server


@pytest.fixture
def media_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "catalog.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    reset_settings()
    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        repo.upsert_profile("default", tmp_path / "profile_default")
        repo.upsert_project(
            ProjectRecord(
                id="project-record-1",
                profile_name="default",
                flow_project_id="project-1",
                title=None,
                source="cli",
            )
        )
        repo.upsert_asset(
            AssetRecord(
                id="asset-1",
                profile_name="default",
                flow_project_id="project-1",
                flow_media_id="media-1",
                flow_workflow_id=None,
                flow_media_generation_id=None,
                kind=AssetKind.VIDEO,
                status="pending",
                model=None,
                aspect_ratio=None,
                width=None,
                height=None,
                duration_seconds=None,
                seed=None,
                metadata_json={},
            )
        )


def test_media_check_tool_is_registered() -> None:
    assert "gflow_check_media" in server._tool_manager._tools  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
async def test_media_check_tool_reports_running_and_missing(media_db: None) -> None:
    running = await gflow_check_media(media_id="media-1", check=True)
    missing = await gflow_check_media(media_id="unknown", check=True)

    assert running == {
        "media_id": "media-1",
        "status": "still_running",
        "profile": "default",
        "project_id": "project-1",
        "catalog_status": "pending",
    }
    assert missing == {
        "media_id": "unknown",
        "status": "no_record",
        "profile": None,
        "project_id": None,
        "catalog_status": None,
    }
