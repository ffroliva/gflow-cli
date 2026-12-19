"""`gflow data usage`: images gflow generated per Flow daily-limit pool (#2000)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main
from gflow_cli.data.image_usage import ImageEvent, current_windows
from gflow_cli.data.models import (
    AssetKind,
    AssetRecord,
    OperationAssetRole,
    OperationKind,
    OperationRecord,
    OperationStatus,
)
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.services.image_usage import collect_image_usage

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
NB3 = "BELUGA_THINKING_MED"


def _event(hours: float, model: str = NB3, images: int = 1, profile: str = "a") -> ImageEvent:
    return ImageEvent(profile=profile, model=model, at=T0 + timedelta(hours=hours), images=images)


def _at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def test_generations_within_a_day_are_one_window() -> None:
    (window,) = current_windows([_event(20, images=2), _event(0)], now=_at(21))

    assert window.pool == "Nano Banana 3"
    assert window.images == 3
    assert window.first_use == T0
    assert window.resets_at == _at(24)


def test_a_generation_after_the_reset_opens_a_new_window() -> None:
    (window,) = current_windows([_event(0), _event(20), _event(24)], now=_at(30))

    assert window.images == 1
    assert window.first_use == _at(24)


def test_an_expired_window_is_not_listed() -> None:
    # A rolling "last 24 hours" query would still count the generation at +20 h.
    assert current_windows([_event(0), _event(20)], now=_at(25)) == []


def test_nano_banana_2_1_and_2_lite_share_a_pool() -> None:
    events = [_event(0, model="NARWHAL"), _event(1, model="HARBOR_SEAL")]

    (window,) = current_windows(events, now=_at(2))

    assert window.pool == "Nano Banana 2.1 & 2 Lite"
    assert window.images == 2


def test_profiles_and_pools_never_share_a_window() -> None:
    events = [_event(0), _event(1, profile="b"), _event(2, model="GEM_PIX_2")]

    windows = current_windows(events, now=_at(3))

    assert [(w.profile, w.pool, w.images) for w in windows] == [
        ("a", "Nano Banana 3", 1),
        ("a", "Nano Banana Pro", 1),
        ("b", "Nano Banana 3", 1),
    ]


def record(
    db: Path,
    key: str,
    mode: OperationKind,
    model: str | None,
    outputs: int,
    profile: str = "a",
    status: OperationStatus | None = None,
    asset_model: str | None = None,
) -> None:
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        repo.upsert_profile(profile, db.parent / profile)
        repo.insert_operation(
            OperationRecord(
                id=key,
                profile_name=profile,
                flow_project_id="p",
                command="image",
                mode=mode,
                status=status or (OperationStatus.SUCCEEDED if outputs else OperationStatus.FAILED),
                flow_operation_id=None,
                flow_batch_id=None,
                prompt=None,
                prompt_hash=None,
                prompt_redacted=False,
                model=model,
                aspect_ratio=None,
                error_type=None,
                error_detail=None,
            ),
        )
        for index in range(outputs):
            asset_id = f"{key}-{index}"
            repo.upsert_asset(
                AssetRecord(
                    id=asset_id,
                    profile_name=profile,
                    flow_project_id="p",
                    flow_media_id=asset_id,
                    flow_workflow_id=None,
                    flow_media_generation_id=None,
                    kind=AssetKind.IMAGE,
                    status="ready",
                    model=asset_model,
                    aspect_ratio=None,
                    width=None,
                    height=None,
                    duration_seconds=None,
                    seed=None,
                    metadata_json={},
                ),
            )
            repo.link_operation_asset(key, asset_id, OperationAssetRole.OUTPUT, index)


def test_counts_output_images_and_skips_uploads_and_failures(tmp_path: Path) -> None:
    db = tmp_path / "gflow.db"
    record(db, "two", OperationKind.T2I, NB3, outputs=2)
    record(db, "edit", OperationKind.I2I, NB3, outputs=1)
    record(db, "failed", OperationKind.T2I, NB3, outputs=0)
    # Generated but not downloaded (#1035): a FAILED row whose image still used the limit.
    record(db, "undownloaded", OperationKind.T2I, NB3, outputs=1, status=OperationStatus.FAILED)
    record(db, "upload", OperationKind.UPLOAD_IMAGE, None, outputs=1)
    record(db, "other", OperationKind.T2I, NB3, outputs=1, profile="b")

    payload = collect_image_usage(profile="a", db_path=db)

    (window,) = payload["windows"]
    assert (window["profile"], window["pool"], window["images"]) == ("a", "Nano Banana 3", 4)
    assert "only images gflow generated" in payload["note"].lower()
    assert (
        "incomplete character creations, character images without a recorded model"
        in payload["note"]
    )


def test_t2i_counts_under_the_requested_model_whatever_flow_names_the_asset(
    tmp_path: Path,
) -> None:
    db = tmp_path / "gflow.db"
    # Flow may name a Nano Banana 2.1 image by another wire token; the request decides the pool.
    record(db, "t2i", OperationKind.T2I, "NARWHAL", outputs=2, asset_model="BELUGA")

    payload = collect_image_usage(profile="a", db_path=db)

    assert [(w["pool"], w["images"]) for w in payload["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 2),
    ]


def test_counts_generated_character_images_per_model_and_skips_untyped_characters(
    tmp_path: Path,
) -> None:
    db = tmp_path / "gflow.db"
    record(db, "t2i", OperationKind.T2I, "NARWHAL", outputs=1)
    record(
        db,
        "char-n2",
        OperationKind.CHARACTER,
        "NARWHAL",
        outputs=2,
        asset_model="NARWHAL",
    )
    record(
        db,
        "char-pro",
        OperationKind.CHARACTER,
        "GEM_PIX_2",
        outputs=1,
        asset_model="GEM_PIX_2",
    )
    # File-built or pre-fix character with no model is not counted.
    record(db, "char-files", OperationKind.CHARACTER, None, outputs=2)

    payload = collect_image_usage(profile="a", db_path=db)

    assert [(w["pool"], w["images"]) for w in payload["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 3),
        ("Nano Banana Pro", 1),
    ]


def test_incomplete_character_operations_are_excluded_even_with_output_links(
    tmp_path: Path,
) -> None:
    db = tmp_path / "gflow.db"
    record(
        db,
        "char-started",
        OperationKind.CHARACTER,
        "NARWHAL",
        outputs=1,
        asset_model="NARWHAL",
        status=OperationStatus.STARTED,
    )
    record(
        db,
        "char-failed",
        OperationKind.CHARACTER,
        "NARWHAL",
        outputs=1,
        asset_model="NARWHAL",
        status=OperationStatus.FAILED,
    )

    payload = collect_image_usage(profile="a", db_path=db)

    assert payload["windows"] == []


def test_character_duplicate_slot_asset_links_count_once(tmp_path: Path) -> None:
    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        repo.upsert_profile("a", db.parent / "a")
        repo.insert_operation(
            OperationRecord(
                id="char-dup",
                profile_name="a",
                flow_project_id="p",
                command="character create",
                mode=OperationKind.CHARACTER,
                status=OperationStatus.SUCCEEDED,
                flow_operation_id="ent-dup",
                flow_batch_id=None,
                prompt=None,
                prompt_hash=None,
                prompt_redacted=False,
                model="NARWHAL",
                aspect_ratio=None,
                error_type=None,
                error_detail=None,
            )
        )
        repo.upsert_asset(
            AssetRecord(
                id="dup-asset",
                profile_name="a",
                flow_project_id="p",
                flow_media_id="shared-media-id",
                flow_workflow_id="wf-0",
                flow_media_generation_id=None,
                kind=AssetKind.IMAGE,
                status="ready",
                model="NARWHAL",
                aspect_ratio=None,
                width=None,
                height=None,
                duration_seconds=None,
                seed=None,
                metadata_json={},
            )
        )
        repo.link_operation_asset("char-dup", "dup-asset", OperationAssetRole.OUTPUT, 0)
        repo.link_operation_asset("char-dup", "dup-asset", OperationAssetRole.OUTPUT, 1)

    payload = collect_image_usage(profile="a", db_path=db)

    assert [(w["pool"], w["images"]) for w in payload["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 1),
    ]


def test_counts_character_slots_with_distinct_asset_models_separately(tmp_path: Path) -> None:
    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        repo.upsert_profile("a", db.parent / "a")
        repo.insert_operation(
            OperationRecord(
                id="char-mixed",
                profile_name="a",
                flow_project_id="p",
                command="character create",
                mode=OperationKind.CHARACTER,
                status=OperationStatus.SUCCEEDED,
                flow_operation_id="ent-1",
                flow_batch_id=None,
                prompt=None,
                prompt_hash=None,
                prompt_redacted=False,
                model="NARWHAL",
                aspect_ratio=None,
                error_type=None,
                error_detail=None,
            )
        )
        for index, (asset_id, slot_model) in enumerate(
            [("char-mixed-face", "NARWHAL"), ("char-mixed-body", "GEM_PIX_2")]
        ):
            repo.upsert_asset(
                AssetRecord(
                    id=asset_id,
                    profile_name="a",
                    flow_project_id="p",
                    flow_media_id=asset_id,
                    flow_workflow_id=f"wf-{index}",
                    flow_media_generation_id=None,
                    kind=AssetKind.IMAGE,
                    status="ready",
                    model=slot_model,
                    aspect_ratio=None,
                    width=None,
                    height=None,
                    duration_seconds=None,
                    seed=None,
                    metadata_json={},
                )
            )
            repo.link_operation_asset("char-mixed", asset_id, OperationAssetRole.OUTPUT, index)

    payload = collect_image_usage(profile="a", db_path=db)

    assert [(w["pool"], w["images"]) for w in payload["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 1),
        ("Nano Banana Pro", 1),
    ]


def test_character_slot_without_model_is_not_counted_under_face_model(tmp_path: Path) -> None:
    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        repo.upsert_profile("a", db.parent / "a")
        repo.insert_operation(
            OperationRecord(
                id="char-unknown-body",
                profile_name="a",
                flow_project_id="p",
                command="character create",
                mode=OperationKind.CHARACTER,
                status=OperationStatus.SUCCEEDED,
                flow_operation_id="ent-unknown-body",
                flow_batch_id=None,
                prompt=None,
                prompt_hash=None,
                prompt_redacted=False,
                model="NARWHAL",
                aspect_ratio=None,
                error_type=None,
                error_detail=None,
            )
        )
        for index, (asset_id, model) in enumerate(
            [("known-face", "NARWHAL"), ("unknown-body", None)]
        ):
            repo.upsert_asset(
                AssetRecord(
                    id=asset_id,
                    profile_name="a",
                    flow_project_id="p",
                    flow_media_id=asset_id,
                    flow_workflow_id=f"wf-{index}",
                    flow_media_generation_id=None,
                    kind=AssetKind.IMAGE,
                    status="ready",
                    model=model,
                    aspect_ratio=None,
                    width=None,
                    height=None,
                    duration_seconds=None,
                    seed=None,
                    metadata_json={},
                )
            )
            repo.link_operation_asset(
                "char-unknown-body", asset_id, OperationAssetRole.OUTPUT, index
            )

    payload = collect_image_usage(profile="a", db_path=db)

    assert [(w["pool"], w["images"]) for w in payload["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 1),
    ]


def test_counts_resumed_character_slot_at_its_own_generation_timestamp(tmp_path: Path) -> None:
    db = tmp_path / "gflow.db"
    expired = (datetime.now(UTC) - timedelta(hours=30)).isoformat()
    fresh = datetime.now(UTC).isoformat()
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        repo.upsert_profile("a", db.parent / "a")
        repo.insert_operation(
            OperationRecord(
                id="char-resumed-day2",
                profile_name="a",
                flow_project_id="p",
                command="character create",
                mode=OperationKind.CHARACTER,
                status=OperationStatus.SUCCEEDED,
                flow_operation_id="ent-2",
                flow_batch_id=None,
                prompt=None,
                prompt_hash=None,
                prompt_redacted=False,
                model="NARWHAL",
                aspect_ratio=None,
                error_type=None,
                error_detail=None,
                started_at=expired,
            )
        )
        for index, (asset_id, created_at) in enumerate(
            [("char-resumed-face", expired), ("char-resumed-body", fresh)]
        ):
            repo.upsert_asset(
                AssetRecord(
                    id=asset_id,
                    profile_name="a",
                    flow_project_id="p",
                    flow_media_id=asset_id,
                    flow_workflow_id=f"wf-{index}",
                    flow_media_generation_id=None,
                    kind=AssetKind.IMAGE,
                    status="ready",
                    model="NARWHAL",
                    aspect_ratio=None,
                    width=None,
                    height=None,
                    duration_seconds=None,
                    seed=None,
                    metadata_json={},
                    created_at=created_at,
                )
            )
            repo.link_operation_asset(
                "char-resumed-day2", asset_id, OperationAssetRole.OUTPUT, index
            )

    payload = collect_image_usage(profile="a", db_path=db)

    assert [(w["pool"], w["images"]) for w in payload["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 1),
    ]


def test_no_catalog_file_is_empty_and_creates_nothing(tmp_path: Path) -> None:
    db = tmp_path / "gflow.db"

    assert collect_image_usage(profile=None, db_path=db)["windows"] == []
    assert not db.exists()


@pytest.fixture
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "gflow.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))
    record(db, "one", OperationKind.T2I, NB3, outputs=1)
    return db


def test_cli_json_is_the_shared_payload(catalog: Path) -> None:
    result = CliRunner().invoke(main, ["data", "usage", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == collect_image_usage(profile=None, db_path=catalog)


def test_cli_table_states_the_scope(catalog: Path) -> None:
    result = CliRunner().invoke(main, ["data", "usage"], env={"COLUMNS": "200"})

    assert result.exit_code == 0, result.output
    assert "Nano Banana 3" in result.output
    assert "only images gflow generated" in result.output.lower()


@pytest.mark.asyncio
async def test_mcp_tool_returns_the_cli_payload(catalog: Path) -> None:
    from gflow_cli.mcp import image_usage_tools

    assert await image_usage_tools.gflow_image_usage() == collect_image_usage(
        profile=None, db_path=catalog
    )


@pytest.mark.asyncio
async def test_gemini_api_images_use_no_flow_limit(catalog: Path) -> None:
    from gflow_cli.mcp import image_usage_tools

    record(catalog, "api", OperationKind.T2I, NB3, outputs=1, profile="gemini.api")

    assert collect_image_usage(profile="gemini.api", db_path=catalog)["windows"] == []
    for payload in (
        collect_image_usage(profile=None, db_path=catalog),
        await image_usage_tools.gflow_image_usage(),
    ):
        assert [w["profile"] for w in payload["windows"]] == ["a"]
