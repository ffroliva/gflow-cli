"""CLI integration tests for `gflow data list ...`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main
from tests.fixtures.seeded_catalog import build_seeded_catalog


@pytest.fixture
def seeded_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "catalog.db"
    store, _repo = build_seeded_catalog(db)
    store.close()
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))
    return db


@pytest.fixture
def empty_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from gflow_cli.data.store import DataStore

    db = tmp_path / "empty.db"
    DataStore.open(db).close()
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))
    return db


# ─── projects ────────────────────────────────────────────────────────────────


def test_data_list_projects_default(seeded_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "list", "projects"])
    assert result.exit_code == 0
    assert "alice" in result.output
    assert "title" in result.output


def test_emit_projects_table(capsys: pytest.CaptureFixture[str]) -> None:
    from datetime import UTC, datetime

    from gflow_cli.cli_data import _emit_projects_table
    from gflow_cli.data.queries import ProjectRow

    row = ProjectRow(
        project_id="flow-proj-001",
        profile="alice",
        created_at=datetime.now(UTC),
        image_count=2,
        video_count=1,
        title="My Project",
    )
    _emit_projects_table([row])
    captured = capsys.readouterr().out
    assert "PROJECT_ID" in captured
    assert "TITLE" in captured
    assert "My Project" in captured


def test_data_list_projects_json(seeded_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "list", "projects", "--json"])
    assert result.exit_code == 0
    rows = [json.loads(ln) for ln in result.output.splitlines() if ln.strip()]
    assert len(rows) == 4
    assert "project_id" in rows[0]
    assert "image_count" in rows[0]
    assert "title" in rows[0]
    assert rows[0]["title"] is not None


def test_data_list_projects_profile_filter(seeded_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "list", "projects", "--profile", "alice", "--json"])
    assert result.exit_code == 0
    rows = [json.loads(ln) for ln in result.output.splitlines() if ln.strip()]
    assert len(rows) == 2
    assert all(r["profile"] == "alice" for r in rows)


def test_data_list_projects_pagination(seeded_db: Path) -> None:
    page1 = CliRunner().invoke(
        main, ["data", "list", "projects", "--limit", "2", "--offset", "0", "--json"]
    )
    page2 = CliRunner().invoke(
        main, ["data", "list", "projects", "--limit", "2", "--offset", "2", "--json"]
    )
    assert page1.exit_code == 0
    assert page2.exit_code == 0
    p1 = {json.loads(ln)["project_id"] for ln in page1.output.splitlines() if ln.strip()}
    p2 = {json.loads(ln)["project_id"] for ln in page2.output.splitlines() if ln.strip()}
    assert p1 & p2 == set()


def test_data_list_projects_invalid_limit(seeded_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "list", "projects", "--limit", "0"])
    assert result.exit_code == 2


def test_data_list_projects_empty_catalog(empty_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "list", "projects"])
    assert result.exit_code == 0
    result_json = CliRunner().invoke(main, ["data", "list", "projects", "--json"])
    assert result_json.exit_code == 0
    assert result_json.output.strip() == ""


# ─── images ──────────────────────────────────────────────────────────────────


def test_data_list_images_json(seeded_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "list", "images", "--json"])
    assert result.exit_code == 0
    rows = [json.loads(ln) for ln in result.output.splitlines() if ln.strip()]
    assert len(rows) == 8


def test_data_list_images_profile_filter(seeded_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "list", "images", "--profile", "alice", "--json"])
    assert result.exit_code == 0
    rows = [json.loads(ln) for ln in result.output.splitlines() if ln.strip()]
    assert len(rows) == 4


# ─── videos ──────────────────────────────────────────────────────────────────


def test_data_list_videos_json(seeded_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "list", "videos", "--json"])
    assert result.exit_code == 0
    rows = [json.loads(ln) for ln in result.output.splitlines() if ln.strip()]
    assert len(rows) == 2
    assert all(row["status"] == "ready" for row in rows)  # #896/#898: status is visible


def test_data_list_videos_filter_no_match(seeded_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "list", "videos", "--profile", "bob", "--json"])
    assert result.exit_code == 0
    assert result.output.strip() == ""


def test_data_list_videos_null_duration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: a video row with NULL duration_seconds (e.g. omni-flash t2v,
    where the response shape omits duration) must not crash list_videos with
    TypeError on float(None). Both JSON output and the Rich table renderer
    must handle a None duration cleanly."""
    import uuid
    from datetime import UTC, datetime

    from gflow_cli.data.models import AssetKind, AssetRecord, ProjectRecord
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore

    db = tmp_path / "null_duration.db"
    store = DataStore.open(db)
    try:
        repo = DataRepository(store)
        now_iso = datetime.now(UTC).isoformat()
        repo.upsert_profile(name="someone", profile_dir=tmp_path / "profile_someone")
        repo.upsert_project(
            ProjectRecord(
                id=str(uuid.uuid4()),
                profile_name="someone",
                flow_project_id="proj-x",
                title="null-duration regression",
                source="cli",
                created_at=now_iso,
            )
        )
        repo.upsert_asset(
            AssetRecord(
                id=str(uuid.uuid4()),
                profile_name="someone",
                flow_project_id="proj-x",
                flow_media_id="vid-null-duration",
                flow_workflow_id=None,
                flow_media_generation_id=None,
                kind=AssetKind.VIDEO,
                status="ready",
                model="omni-flash",
                aspect_ratio="16:9",
                width=1280,
                height=720,
                duration_seconds=None,
                seed=None,
                metadata_json={},
                created_at=now_iso,
            )
        )
    finally:
        store.close()
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))

    result_json = CliRunner().invoke(main, ["data", "list", "videos", "--json"])
    assert result_json.exit_code == 0, result_json.output
    rows = [json.loads(ln) for ln in result_json.output.splitlines() if ln.strip()]
    assert len(rows) == 1
    assert rows[0]["duration"] is None

    result_tbl = CliRunner().invoke(main, ["data", "list", "videos"])
    assert result_tbl.exit_code == 0, result_tbl.output
    assert "vid-null-duration" in result_tbl.output


# ─── profiles ────────────────────────────────────────────────────────────────


def test_data_list_profiles(seeded_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "list", "profiles", "--json"])
    assert result.exit_code == 0
    rows = [json.loads(ln) for ln in result.output.splitlines() if ln.strip()]
    assert len(rows) == 3
    assert {r["profile_name"] for r in rows} == {"alice", "bob", "carol"}


def test_data_list_profiles_no_profile_option(seeded_db: Path) -> None:
    """The profiles subcommand has no --profile flag."""
    result = CliRunner().invoke(main, ["data", "list", "profiles", "--profile", "alice"])
    assert result.exit_code == 2


# ─── --all-copies ────────────────────────────────────────────────────────────


def test_data_list_images_all_copies_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--all-copies returns one row per local_file; duplicate asset appears twice."""
    import uuid
    from datetime import UTC, datetime, timedelta

    from gflow_cli.data.models import AssetKind, AssetRecord, LocalFileRecord, ProjectRecord
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore

    db = tmp_path / "all_copies.db"
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        now = datetime.now(UTC)
        repo.upsert_profile("tester", tmp_path / "p")
        repo.upsert_project(
            ProjectRecord(
                id=str(uuid.uuid4()),
                profile_name="tester",
                flow_project_id="proj-ac",
                title="all-copies test",
                source="cli",
                created_at=now.isoformat(),
            )
        )
        asset_id = str(uuid.uuid4())
        repo.upsert_asset(
            AssetRecord(
                id=asset_id,
                profile_name="tester",
                flow_project_id="proj-ac",
                flow_media_id="img-ac-001",
                flow_workflow_id=None,
                flow_media_generation_id=None,
                kind=AssetKind.IMAGE,
                status="ready",
                model="imagen-3.0-fast-generate-001",
                aspect_ratio="1:1",
                width=512,
                height=512,
                duration_seconds=None,
                seed=1,
                metadata_json={},
                created_at=now.isoformat(),
            )
        )
        for i in range(2):
            repo.upsert_local_file(
                LocalFileRecord(
                    id=str(uuid.uuid4()),
                    profile_name="tester",
                    asset_id=asset_id,
                    path=Path(f"/tmp/gflow/tester/copy_{i}.png"),
                    media_type="image/png",
                    bytes=1024,
                    sha256=None,
                    created_at=(now + timedelta(seconds=i)).isoformat(),
                )
            )

    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))

    # default (aggregated): 1 row with copy_count=2
    result = CliRunner().invoke(main, ["data", "list", "images", "--json"])
    assert result.exit_code == 0, result.output
    rows = [json.loads(ln) for ln in result.output.splitlines() if ln.strip()]
    assert len(rows) == 1
    assert rows[0]["copy_count"] == 2

    # --all-copies: 2 rows
    result2 = CliRunner().invoke(main, ["data", "list", "images", "--all-copies", "--json"])
    assert result2.exit_code == 0, result2.output
    rows2 = [json.loads(ln) for ln in result2.output.splitlines() if ln.strip()]
    assert len(rows2) == 2


# ─── prune ───────────────────────────────────────────────────────────────────


def _seed_with_dead_path(db_path: Path, *, live_path: Path, dead_path: Path) -> None:
    """Seed a DB with one image asset having two local_files: one live, one dead."""
    import uuid
    from datetime import UTC, datetime

    from gflow_cli.data.models import AssetKind, AssetRecord, LocalFileRecord, ProjectRecord
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore

    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        now = datetime.now(UTC).isoformat()
        repo.upsert_profile("tester", db_path.parent / "p")
        repo.upsert_project(
            ProjectRecord(
                id=str(uuid.uuid4()),
                profile_name="tester",
                flow_project_id="proj-prune",
                title="prune test",
                source="cli",
                created_at=now,
            )
        )
        asset_id = str(uuid.uuid4())
        repo.upsert_asset(
            AssetRecord(
                id=asset_id,
                profile_name="tester",
                flow_project_id="proj-prune",
                flow_media_id="img-prune-001",
                flow_workflow_id=None,
                flow_media_generation_id=None,
                kind=AssetKind.IMAGE,
                status="ready",
                model="imagen-3.0-fast-generate-001",
                aspect_ratio="1:1",
                width=512,
                height=512,
                duration_seconds=None,
                seed=1,
                metadata_json={},
                created_at=now,
            )
        )
        live_path.write_bytes(b"x")
        for path in (live_path, dead_path):
            repo.upsert_local_file(
                LocalFileRecord(
                    id=str(uuid.uuid4()),
                    profile_name="tester",
                    asset_id=asset_id,
                    path=path,
                    media_type="image/png",
                    bytes=1,
                    sha256=None,
                    created_at=now,
                )
            )


def test_data_prune_dry_run_reports_dead_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = tmp_path / "live.png"
    dead = tmp_path / "dead.png"  # intentionally NOT created
    db = tmp_path / "prune.db"
    _seed_with_dead_path(db, live_path=live, dead_path=dead)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))

    result = CliRunner().invoke(main, ["data", "prune", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "dead" in result.output.lower()
    assert str(dead) in result.output
    assert "no changes made" in result.output.lower()

    # dry-run must not delete anything
    from gflow_cli.data.store import DataStore

    with DataStore.open(db) as store:
        count = store.conn.execute("SELECT COUNT(*) FROM local_files").fetchone()[0]
    assert count == 2


def test_data_prune_deletes_dead_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = tmp_path / "live.png"
    dead = tmp_path / "dead.png"
    db = tmp_path / "prune.db"
    _seed_with_dead_path(db, live_path=live, dead_path=dead)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))

    result = CliRunner().invoke(main, ["data", "prune"])
    assert result.exit_code == 0, result.output
    assert "pruned" in result.output.lower()

    from gflow_cli.data.store import DataStore

    with DataStore.open(db) as store:
        rows = store.conn.execute("SELECT path FROM local_files").fetchall()
    paths = [r["path"] for r in rows]
    assert len(paths) == 1
    assert str(live) in paths[0]


def test_data_prune_no_dead_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """prune on a fresh (empty) DB exits cleanly with a 'nothing found' message."""
    from gflow_cli.data.store import DataStore

    db = tmp_path / "clean.db"
    DataStore.open(db).close()
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))

    result = CliRunner().invoke(main, ["data", "prune"])
    assert result.exit_code == 0
    assert "no dead" in result.output.lower()


# ─── error handling ──────────────────────────────────────────────────────────


def test_data_list_db_missing_exits_0_with_empty_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closes #88 — a missing DB path is no longer an error.

    `_safe_db` now routes through `DataStore.open`, which auto-creates the file
    and runs migrations. A first-time user (or anyone recovering from #86 by
    deleting the DB) sees zero rows and exit 0, not a `DataStoreError`/exit 16.
    """
    missing = tmp_path / "does-not-exist.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(missing))
    result = CliRunner().invoke(main, ["data", "list", "projects"])
    assert result.exit_code == 0, result.output
    # DataStore.open is responsible for creating the file + applying migrations.
    assert missing.exists(), "DataStore.open must create the catalog file"


# ─── data download (#865) ────────────────────────────────────────────────────


def _fake_download(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Stub the service so the CLI layer is tested without a browser."""
    from gflow_cli.services.media_recovery import DownloadedMedia

    written = tmp_path / "9ad33c78.mp4"
    written.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    async def _fake(*, media_id: str, profile: str | None, out_dir: Path | None) -> DownloadedMedia:
        return DownloadedMedia(
            media_id=media_id,
            workflow_id="wf-42",
            profile_name=profile or "alice",
            project_id="flow-proj-alice-000",
            path=written,
            bytes=written.stat().st_size,
        )

    monkeypatch.setattr("gflow_cli.cli_data.download_media", _fake)


def test_data_download_prints_a_table(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _fake_download(monkeypatch, tmp_path)
    result = CliRunner().invoke(main, ["data", "download", "9ad33c78"])

    assert result.exit_code == 0, result.output
    assert "9ad33c78" in result.output
    assert "flow-proj-alice-000" in result.output


def test_data_download_emits_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _fake_download(monkeypatch, tmp_path)
    result = CliRunner().invoke(main, ["data", "download", "9ad33c78", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output.strip().splitlines()[-1])
    assert payload["media_id"] == "9ad33c78"
    assert payload["workflow_id"] == "wf-42"
    assert payload["bytes"] > 0
    assert payload["path"].endswith(".mp4")


def test_data_download_reports_a_catalog_miss(empty_db: Path) -> None:
    """Exit 16 (DataStoreError family) when no row exists — no browser is launched."""
    result = CliRunner().invoke(main, ["data", "download", "does-not-exist"])

    assert result.exit_code == 16, result.output


def test_data_media_prints_the_row(seeded_db: Path) -> None:
    """`data media` and `data download` share one resolver — cover its read path."""
    result = CliRunner().invoke(main, ["data", "media", "vid-media-alice-0"])

    assert result.exit_code == 0, result.output
    assert "alice" in result.output
    assert "flow-proj-alice-000" in result.output


def test_data_media_reports_an_unknown_id(empty_db: Path) -> None:
    result = CliRunner().invoke(main, ["data", "media", "nope"])

    assert result.exit_code == 16, result.output


# ─── data media --check (#897) ───────────────────────────────────────────────


def _fake_check(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    """Stub the service so the CLI layer is tested without a browser."""
    from gflow_cli.services.media_recovery import MediaCheck

    seen: list[str | None] = []

    async def _fake(*, media_id: str, profile: str | None) -> MediaCheck:
        seen.append(profile)
        return MediaCheck(
            media_id=media_id,
            profile_name="alice",
            project_id="flow-proj-alice-000",
            state="failed",
            flow_status=4,
            workflow_id="wf-42",
            failure_message="Flow failed the generation (code 13): Generation job failed",
            local_state="pending",
            catalog_status="pending",
            local_files=(),
        )

    monkeypatch.setattr("gflow_cli.cli_data.check_media", _fake)
    return seen


@pytest.mark.parametrize("fmt", [["-o", "json"], ["--json"]])
def test_data_media_check_emits_flows_answer_as_json_897(
    monkeypatch: pytest.MonkeyPatch, fmt: list[str]
) -> None:
    seen = _fake_check(monkeypatch)

    result = CliRunner().invoke(
        main, ["data", "media", "vid-1", "--check", "--profile", "alice", *fmt]
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "media_id": "vid-1",
        "state": "failed",
        "profile": "alice",
        "project_id": "flow-proj-alice-000",
        "workflow_id": "wf-42",
        "flow_status": 4,
        "failure_message": "Flow failed the generation (code 13): Generation job failed",
        "local_state": "pending",
        "catalog_status": "pending",
        "local_files": [],
    }
    assert seen == ["alice"]


def test_data_media_check_prints_a_table_897(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_check(monkeypatch)

    result = CliRunner().invoke(main, ["data", "media", "vid-1", "--check", "-o", "table"])

    assert result.exit_code == 0, result.output
    assert "failed" in result.output
    assert "failure_message" in result.output
    assert "Generation job" in result.output


@pytest.mark.parametrize("fmt", [["--json"], ["-o", "json"]])
def test_data_media_json_without_check_prints_the_catalog_record(
    seeded_db: Path, fmt: list[str]
) -> None:
    """One JSON document from the catalog, prompt history included (#2237)."""
    result = CliRunner().invoke(main, ["data", "media", "vid-media-alice-0", *fmt])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert (payload["media_id"], payload["kind"]) == ("vid-media-alice-0", "video")
    assert payload["submitted_prompt"] == payload["prompt"]
    assert payload["tools"] == []


def test_data_media_table_shows_both_prompts_and_every_tool_step(seeded_db: Path) -> None:
    import sqlite3

    steps = [
        {"name": "one", "outcome": "applied", "text": "a [bold] cat"},
        {"name": "two", "outcome": "skipped"},
    ]
    with sqlite3.connect(seeded_db) as conn:
        conn.execute(
            "UPDATE operations SET prompt = 'cat', expanded_prompt = 'a [bold] cat',"
            " metadata_json = ? WHERE id IN (SELECT oa.operation_id FROM operation_assets oa"
            " JOIN assets a ON a.id = oa.asset_id WHERE a.flow_media_id = 'vid-media-alice-0')",
            (json.dumps({"tools": steps}),),
        )
    result = CliRunner().invoke(main, ["data", "media", "vid-media-alice-0"])

    assert result.exit_code == 0, result.output
    assert result.output.count("a [bold] cat") == 2  # the markup is printed, not interpreted
    assert "one (applied)" in result.output
    assert "two (skipped)" in result.output


def test_data_media_check_refuses_an_id_under_two_profiles_897(seeded_db: Path) -> None:
    """Finding 7: cross-profile ambiguity under --check is the shared exit-16 error,
    reported before any browser opens."""
    from gflow_cli.data.store import DataStore

    with DataStore.open(seeded_db) as store:
        store.conn.execute(
            "INSERT INTO assets (id, profile_name, flow_project_id, flow_media_id, kind,"
            " status, created_at)"
            " VALUES ('dup', 'bob', 'flow-proj-bob-000', 'vid-media-alice-0', 'video',"
            " 'ready', '2026-09-17T00:00:00Z')"
        )
        store.conn.commit()

    result = CliRunner().invoke(main, ["data", "media", "vid-media-alice-0", "--check", "--json"])

    assert result.exit_code == 16, result.output
    assert "multiple profiles" in result.output


def test_data_media_check_reports_an_unknown_id_897(empty_db: Path) -> None:
    """No catalog row means no project id to build the clip route from: exit 16."""
    result = CliRunner().invoke(main, ["data", "media", "nope", "--check"])

    assert result.exit_code == 16, result.output


# ---------------------------------------------------------------------------
# gflow data stats — Task 4 (#1164)
# ---------------------------------------------------------------------------


def test_cli_stats_json_has_commands_and_generations(
    seeded_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from gflow_cli import telemetry

    monkeypatch.delenv("GFLOW_CLI_TELEMETRY", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    home = tmp_path / "gflow_home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    telemetry.killed.cache_clear()

    telemetry.record("cli", "image t2i", [], "0", 1.0)
    telemetry.record("mcp", "video t2v", [], "0", 2.0)

    result = CliRunner().invoke(main, ["data", "stats", "--json"])
    assert result.exit_code == 0, result.output

    data = json.loads(result.output)
    assert data["weeks"] == 12
    assert data["telemetry"]["state"] == "on"
    assert data["telemetry"]["switch"] is None
    assert "report" in data["telemetry"]

    # Commands sorted by n desc then command
    cmds = data["commands"]
    assert isinstance(cmds, list)
    assert {"surface": "cli", "command": "image t2i", "n": 1} in cmds
    assert {"surface": "mcp", "command": "video t2v", "n": 1} in cmds

    # Generations from seeded_db
    gens = data["generations"]
    assert isinstance(gens, list)
    assert len(gens) > 0
    for g in gens:
        assert "command" in g
        assert "model" in g
        assert "status" in g
        assert "month" in g
        assert "n" in g
    telemetry.killed.cache_clear()


def test_cli_stats_empty_catalog_and_no_counters(
    empty_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from gflow_cli import telemetry

    monkeypatch.delenv("GFLOW_CLI_TELEMETRY", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    home = tmp_path / "gflow_home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    telemetry.killed.cache_clear()

    result = CliRunner().invoke(main, ["data", "stats"])
    assert result.exit_code == 0, result.output
    assert "No usage recorded." in result.output
    telemetry.killed.cache_clear()


def test_cli_stats_when_killed_says_counters_are_off(
    empty_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import telemetry

    monkeypatch.setenv("GFLOW_CLI_TELEMETRY", "0")
    telemetry.killed.cache_clear()

    # Human output
    result = CliRunner().invoke(main, ["data", "stats"])
    assert result.exit_code == 0, result.output
    assert "Usage counters are off (GFLOW_CLI_TELEMETRY)." in result.output

    # JSON output
    result_json = CliRunner().invoke(main, ["data", "stats", "--json"])
    assert result_json.exit_code == 0, result_json.output
    data = json.loads(result_json.output)
    assert data["telemetry"]["state"] == "off"
    assert data["telemetry"]["switch"] == "GFLOW_CLI_TELEMETRY"
    assert "report" in data["telemetry"]
    assert data["commands"] is None  # Off must never read as zero usage
    telemetry.killed.cache_clear()


def test_cli_stats_invalid_weeks(seeded_db: Path) -> None:
    res_0 = CliRunner().invoke(main, ["data", "stats", "--weeks", "0"])
    assert res_0.exit_code == 2

    res_54 = CliRunner().invoke(main, ["data", "stats", "--weeks", "54"])
    assert res_54.exit_code == 2


def test_cli_data_stats_help_json_option_text() -> None:
    runner = CliRunner()
    result = runner.invoke(main, ["data", "stats", "--help"])
    assert result.exit_code == 0
    assert "-o, --output" in result.output
    assert "--json" in result.output

    list_result = runner.invoke(main, ["data", "list", "projects", "--help"])
    assert list_result.exit_code == 0
    assert "-o, --output" in list_result.output
    assert "--json" in list_result.output


def test_data_media_prints_any_prompt_on_a_cp1252_console(seeded_db: Path) -> None:
    """A piped Windows stdout is often cp1252; the prompt is free text (#846, #2237)."""
    import os
    import sqlite3
    import subprocess
    import sys

    with sqlite3.connect(seeded_db) as conn:
        conn.execute("UPDATE operations SET prompt = 'cat \u2192 \u732b'")
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "GFLOW_CLI_DB_PATH": str(seeded_db)}
    env.pop("PYTHONUTF8", None)
    done = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-m", "gflow_cli.cli", "data", "media", "vid-media-alice-0"],
        capture_output=True,
        env=env,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert b"cat ? ?" in done.stdout
