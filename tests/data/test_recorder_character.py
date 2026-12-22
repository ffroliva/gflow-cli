"""Tests for OperationRecorder.record_character_started / record_character_completed.

Uses a real temp-DB (no mocks) to exercise the full persist-before-spend +
redaction contract described in Phase-2 Task 6 (issue #145).
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from gflow_cli.data.models import AssetRecord
from gflow_cli.data.queries import list_images
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.services.image_usage import collect_image_usage

# ---------------------------------------------------------------------------
# record_character_started
# ---------------------------------------------------------------------------


def test_record_character_started_inserts_started_row(tmp_path: Path) -> None:
    """STARTED row is inserted before any credited operation."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")

        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-char-1",
            entity_id="entity-abc-123",
            name="My Character",
        )

        assert row_id, "must return a non-empty row id"

        row = store.conn.execute(
            "SELECT status, mode, flow_operation_id, metadata_json FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()
        assert row is not None
        assert row["status"] == "started"
        assert row["mode"] == "character"
        # entity_id stored in flow_operation_id AND in metadata_json
        assert row["flow_operation_id"] == "entity-abc-123"
        meta = json.loads(row["metadata_json"])
        assert meta["entity_id"] == "entity-abc-123"
        assert meta["name"] == "My Character"

        # No asset links yet (no credited op)
        links = store.conn.execute(
            "SELECT * FROM operation_assets WHERE operation_id = ?",
            (row_id,),
        ).fetchall()
        assert links == [], "no asset links should exist at STARTED time"


def test_record_character_started_twice_same_project_succeeds(tmp_path: Path) -> None:
    """Two characters in the SAME already-recorded Flow project must both record.

    Live regression: the second call crashed with ``UNIQUE constraint failed:
    projects.profile_name, projects.flow_project_id`` because ``upsert_project``
    conflicted on ``id`` (a fresh random id) instead of the natural key. This
    test reproduces the exact field failure (2nd character, same project).
    """
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")

        row_id_1 = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-shared",
            entity_id="entity-1",
            name="Character One",
        )
        # Second character, SAME project — must NOT raise DataIntegrityError.
        row_id_2 = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-shared",
            entity_id="entity-2",
            name="Character Two",
        )

        assert row_id_1 and row_id_2
        assert row_id_1 != row_id_2

        # Two operation rows.
        op_count = store.conn.execute(
            "SELECT COUNT(*) AS n FROM operations WHERE flow_project_id = ?",
            ("flow-project-shared",),
        ).fetchone()["n"]
        assert op_count == 2

        # Exactly one project row for the shared natural key.
        proj_count = store.conn.execute(
            "SELECT COUNT(*) AS n FROM projects WHERE profile_name = ? AND flow_project_id = ?",
            ("default", "flow-project-shared"),
        ).fetchone()["n"]
        assert proj_count == 1


# ---------------------------------------------------------------------------
# record_character_completed
# ---------------------------------------------------------------------------


def test_record_character_completed_flips_to_succeeded(tmp_path: Path) -> None:
    """STARTED row is updated to SUCCEEDED with workflow + media ids."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")

        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-char-1",
            entity_id="entity-abc-123",
            name="My Character",
        )

        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-1", "wf-2"],
            primary_media_ids=["media-1"],
        )

        row = store.conn.execute(
            "SELECT status, completed_at, metadata_json FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()
        assert row["status"] == "succeeded"
        assert row["completed_at"] is not None

        meta = json.loads(row["metadata_json"])
        assert meta["workflow_ids"] == ["wf-1", "wf-2"]
        assert meta["primary_media_ids"] == ["media-1"]
        # #737: the completion payload replaced the column and lost the identity.
        assert meta["entity_id"] == "entity-abc-123"
        assert meta["name"] == "My Character"


# ---------------------------------------------------------------------------
# Scenario #15 — redaction: personality in "redacted" mode
# ---------------------------------------------------------------------------


def test_personality_redacted_in_redacted_mode(tmp_path: Path) -> None:
    """In redacted mode, personality plaintext must NOT be stored anywhere; hash must be set."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="redacted")

        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-char-2",
            entity_id="entity-pii-999",
            name="PII Character",
        )

        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-x"],
            primary_media_ids=["media-x"],
            personality="Secret PII text",
        )

        row = store.conn.execute(
            "SELECT prompt, prompt_hash, prompt_redacted, metadata_json"
            " FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()

        # Plaintext must be absent
        assert row["prompt"] is None, "plaintext personality must not be stored in redacted mode"
        assert row["prompt_hash"], "hash must be set"
        assert row["prompt_redacted"] == 1, "prompt_redacted flag must be set"

        # Also check metadata doesn't leak the plaintext
        meta_str = row["metadata_json"] or ""
        assert "Secret PII text" not in meta_str


# ---------------------------------------------------------------------------
# Scenario #15b — store mode: personality IS stored
# ---------------------------------------------------------------------------


def test_personality_stored_in_store_mode(tmp_path: Path) -> None:
    """In store mode, personality plaintext is persisted."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")

        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-char-3",
            entity_id="entity-store-1",
            name="Store Character",
        )

        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-store"],
            primary_media_ids=["media-store"],
            personality="Friendly helpful assistant",
        )

        row = store.conn.execute(
            "SELECT prompt, prompt_hash, prompt_redacted FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()

        assert row["prompt"] == "Friendly helpful assistant"
        assert row["prompt_hash"], "hash must also be set in store mode"
        assert row["prompt_redacted"] == 0


# ---------------------------------------------------------------------------
# Scenario #16 — signed-URL redaction in media_metadata
# ---------------------------------------------------------------------------


def test_signed_url_stripped_from_media_metadata(tmp_path: Path) -> None:
    """Signed URL params must never be stored in metadata (redact_metadata contract)."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")

        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-char-4",
            entity_id="entity-url-1",
            name="URL Character",
        )

        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-url"],
            primary_media_ids=["media-url"],
            media_metadata={
                "fife_url": "https://x/i.png?signature=ABC&Expires=999",
                "display_name": "character.png",
            },
        )

        row = store.conn.execute(
            "SELECT metadata_json FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()
        meta_str = row["metadata_json"] or ""

        # None of these signed-URL markers must appear in stored metadata
        assert "signature=ABC" not in meta_str.lower()
        assert "Expires=999" not in meta_str
        assert "fifeUrl" not in meta_str
        # The safe field should still be present
        meta = json.loads(meta_str)
        assert meta.get("media_metadata", {}).get("display_name") == "character.png"


# ---------------------------------------------------------------------------
# Regression — duplicate flow_media_id across slots (agentic slot-add fallback)
# ---------------------------------------------------------------------------


def test_record_character_completed_duplicate_media_id_is_idempotent(tmp_path: Path) -> None:
    """Two slots sharing one flow_media_id must not crash the recorder.

    Under the agentic cohort the classic character-editor slot-add control is
    absent, so the body prompt is submitted to the still-active face slot and
    both slots report the SAME ``flow_media_id``.  ``_record_character_local_files``
    minted a fresh ``id`` per slot, so the second slot violated
    ``UNIQUE(profile_name, flow_media_id)`` -> ``DataIntegrityError``.  The recorder
    must reuse the existing asset id (mirroring ``record_completed_video``).
    See spike 2026-07-09.
    """
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")

        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-dup",
            entity_id="entity-dup-1",
            name="Dup Character",
        )

        face = tmp_path / "face.png"
        face.write_bytes(b"\x89PNG\r\n\x1a\nface-bytes")
        body = tmp_path / "body.png"
        body.write_bytes(b"\x89PNG\r\n\x1a\nbody-bytes")

        # Both slots carry the SAME media id (the agentic fallback bug).
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-dup", "wf-dup"],
            primary_media_ids=["dup-media", "dup-media"],
            image_paths=[str(face), str(body)],
        )

        # Must not raise; exactly ONE asset row for the duplicated media id.
        n = store.conn.execute(
            "SELECT COUNT(*) AS n FROM assets WHERE profile_name = ? AND flow_media_id = ?",
            ("default", "dup-media"),
        ).fetchone()["n"]
        assert n == 1, "duplicate flow_media_id must upsert to a single asset row"


def test_record_character_with_model_and_no_local_files_counts_usage_and_lists_images(
    tmp_path: Path,
) -> None:
    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")

        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-prompts",
            entity_id="entity-p-1",
            name="Nora",
            source="prompts",
            model="NARWHAL",
        )
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-0", "wf-1"],
            primary_media_ids=["m-0", "m-1"],
            model="NARWHAL",
        )

        (op_model,) = store.conn.execute(
            "SELECT model FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()
        asset_models = [
            (r["flow_media_id"], r["model"])
            for r in store.conn.execute(
                "SELECT flow_media_id, model FROM assets ORDER BY flow_media_id"
            ).fetchall()
        ]

    assert op_model == "NARWHAL"
    assert asset_models == [("m-0", "NARWHAL"), ("m-1", "NARWHAL")]
    images = list_images(db_path=db, profile="default", limit=10, offset=0)
    assert {(img.media_id, img.model) for img in images} == {
        ("m-0", "NARWHAL"),
        ("m-1", "NARWHAL"),
    }
    usage = collect_image_usage(profile="default", db_path=db)
    assert [(w["pool"], w["images"]) for w in usage["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 2),
    ]


def test_uncaptioned_character_asset_records_its_project_and_goes_direct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from gflow_cli.api.generation_route import Route, choose_image_route
    from gflow_cli.api.image import Aspect, GenerateImageRequest, ImageRef, Model
    from gflow_cli.api.transports.direct_http._route import direct_only
    from gflow_cli.cli_image import _enrich_uuid_refs
    from gflow_cli.worker.codec import build_image_request

    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-route",
            entity_id="entity-route",
            name="Nora",
            source="prompts",
            model="GEM_PIX_2",
        )
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-route"],
            primary_media_ids=["media-route"],
            model="GEM_PIX_2",
        )
        (recorded_project,) = store.conn.execute(
            "SELECT flow_project_id FROM assets WHERE flow_media_id = 'media-route'"
        ).fetchone()

    import gflow_cli.cli_image as cli_image

    open_db = DataStore.open
    monkeypatch.setattr(cli_image.DataStore, "open", staticmethod(lambda _path: open_db(db)))
    monkeypatch.setattr(
        cli_image,
        "get_settings",
        lambda: SimpleNamespace(resolved_db_path=lambda: db),
    )
    bare = ImageRef(name="media-route")
    [enriched] = _enrich_uuid_refs([bare], "default", project_id="flow-project-route")

    def route(ref: ImageRef) -> Route:
        request = GenerateImageRequest(
            prompt="portrait",
            model=Model.GEM_PIX_2,
            aspect=Aspect.PORTRAIT,
            refs=(ref,),
        )
        return choose_image_route(request, flow_host="flow.google.com", proxy_configured=False)

    assert enriched.in_project is True
    assert not enriched.display_name
    assert recorded_project == "flow-project-route"
    mcp_request = build_image_request(
        {
            "prompt": "portrait",
            "model": "nano-pro",
            "aspect": "9:16",
            "refs": ["media-route"],
            "project_id": "flow-project-route",
            "ref_meta": {
                "media-route": {"flow_project_id": recorded_project},
            },
        }
    )
    assert route(enriched) is route(bare) is Route.DIRECT
    assert mcp_request.refs[0].in_project is True
    assert (
        choose_image_route(mcp_request, flow_host="flow.google.com", proxy_configured=False)
        is Route.DIRECT
    )
    assert direct_only(
        GenerateImageRequest(
            prompt="portrait", model=Model.GEM_PIX_2, aspect=Aspect.PORTRAIT, refs=(enriched,)
        )
    )


def test_uncaptioned_generated_image_in_same_project_is_in_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from gflow_cli.cli_image import _enrich_uuid_refs

    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        repo.upsert_profile("default", tmp_path / "profile_default")
        repo.upsert_asset(
            AssetRecord.minimal_image(
                id="asset-uncaptioned",
                profile_name="default",
                flow_project_id="flow-project-route",
                flow_media_id="media-uncaptioned",
            )
        )

    import gflow_cli.cli_image as cli_image

    open_db = DataStore.open
    monkeypatch.setattr(cli_image.DataStore, "open", staticmethod(lambda _path: open_db(db)))
    monkeypatch.setattr(
        cli_image,
        "get_settings",
        lambda: SimpleNamespace(resolved_db_path=lambda: db),
    )
    [enriched] = _enrich_uuid_refs(
        [cli_image.ImageRef(name="media-uncaptioned")],
        "default",
        project_id="flow-project-route",
    )

    assert not enriched.display_name
    assert enriched.in_project is True
    from gflow_cli.worker.codec import build_image_request

    worker_request = build_image_request(
        {
            "prompt": "portrait",
            "model": "nano-pro",
            "aspect": "9:16",
            "refs": ["media-uncaptioned"],
            "project_id": "flow-project-route",
            "ref_meta": {
                "media-uncaptioned": {"flow_project_id": "flow-project-route"},
            },
        }
    )
    assert worker_request.refs[0].in_project is True


def test_pathless_character_slot_does_not_clear_existing_asset_project(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        repo.upsert_profile("default", tmp_path / "profile_default")
        repo.upsert_asset(
            AssetRecord.minimal_image(
                id="asset-existing",
                profile_name="default",
                flow_project_id="known-project",
                flow_media_id="media-existing",
            )
        )
        recorder = OperationRecorder(repo, prompt_mode="store")
        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="new-character-project",
            entity_id="entity-existing-asset",
            name="Nora",
            source="prompts",
            model="NARWHAL",
        )
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-existing"],
            primary_media_ids=["media-existing"],
            model="NARWHAL",
        )
        (project_id,) = store.conn.execute(
            "SELECT flow_project_id FROM assets WHERE flow_media_id = 'media-existing'"
        ).fetchone()

    assert project_id == "known-project"


def test_failure_after_checkpoint_keeps_checkpointed_slot_timestamp(tmp_path: Path) -> None:
    with DataStore.open(tmp_path / "gflow.db") as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-timestamps",
            entity_id="entity-timestamps",
            name="Nora",
            source="prompts",
            model="NARWHAL",
        )
        recorder.record_character_partial(
            row_id=row_id,
            workflow_ids=["wf-face"],
            primary_media_ids=["media-face"],
            slot_timestamps=["2026-12-14T23:55:00Z"],
        )

        # The exception path re-records partial progress at its later failure time.
        recorder.record_character_partial(
            row_id=row_id,
            workflow_ids=["wf-face"],
            primary_media_ids=["media-face"],
            slot_timestamps=["2026-12-15T00:05:00Z"],
        )
        timestamp = recorder.repository.get_operation_metadata(row_id)["slot_timestamps"]

    assert timestamp == ["2026-12-14T23:55:00Z"]


def test_record_character_completed_repair_is_idempotent_with_assets(tmp_path: Path) -> None:
    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")

        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-repair",
            entity_id="entity-r-1",
            name="Nora",
            source="prompts",
            model="NARWHAL",
        )
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-0", "wf-1"],
            primary_media_ids=["", "m-1"],
            model="NARWHAL",
        )
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-0", "wf-1"],
            primary_media_ids=["m-0", "m-1"],
            model="NARWHAL",
        )

        links = [
            (r["position"], r["flow_media_id"], r["model"])
            for r in store.conn.execute(
                """
                SELECT oa.position, a.flow_media_id, a.model
                  FROM operation_assets oa
                  JOIN assets a ON a.id = oa.asset_id
                 WHERE oa.operation_id = ? AND oa.role = 'output'
                 ORDER BY oa.position
                """,
                (row_id,),
            ).fetchall()
        ]

    assert links == [(0, "m-0", "NARWHAL"), (1, "m-1", "NARWHAL")]


def test_record_character_file_uploads_record_no_model_or_usage(tmp_path: Path) -> None:
    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")

        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-files",
            entity_id="entity-f-1",
            name="Nora",
            source="files",
            model=None,
        )
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-0"],
            primary_media_ids=["m-0"],
            model=None,
        )

        (op_model,) = store.conn.execute(
            "SELECT model FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()
        asset_count = store.conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]

    assert op_model is None
    assert asset_count == 0
    assert collect_image_usage(profile="default", db_path=db)["windows"] == []


def test_record_character_completed_backfills_resumed_started_row_model(tmp_path: Path) -> None:
    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")

        # Simulate a STARTED row created before #2043 with model=None.
        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-resume",
            entity_id="entity-res-1",
            name="Nora",
        )
        face = tmp_path / "face.png"
        face.write_bytes(b"\x89PNG\r\n\x1a\nface")
        recorder.record_character_completed(
            row_id=row_id,
            workflow_ids=["wf-0"],
            primary_media_ids=["m-0"],
            image_paths=[str(face)],
            model="NARWHAL",
            slot_models=["NARWHAL"],
        )

        (op_model,) = store.conn.execute(
            "SELECT model FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()
        (asset_model,) = store.conn.execute(
            "SELECT model FROM assets WHERE flow_media_id = 'm-0'",
        ).fetchone()

    assert op_model == "NARWHAL"
    assert asset_model == "NARWHAL"
    usage = collect_image_usage(profile="default", db_path=db)
    assert [(w["pool"], w["images"]) for w in usage["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 1),
    ]


def test_record_character_completed_keeps_started_when_asset_persistence_fails(
    tmp_path: Path,
) -> None:
    from gflow_cli.errors import DataStoreError

    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")

        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-fail",
            entity_id="entity-fail-1",
            name="Nora",
            model="NARWHAL",
        )
        repo.upsert_asset = MagicMock(side_effect=DataStoreError(detail="disk full"))  # type: ignore[method-assign]

        with pytest.raises(DataStoreError, match="disk full"):
            recorder.record_character_completed(
                row_id=row_id,
                workflow_ids=["wf-0"],
                primary_media_ids=["m-0"],
                model="NARWHAL",
            )

        (status,) = store.conn.execute(
            "SELECT status FROM operations WHERE id = ?",
            (row_id,),
        ).fetchone()

    assert status == "started"


def test_re_recording_a_slot_keeps_what_the_sync_wrote_on_the_asset(tmp_path: Path) -> None:
    """A repair re-records every slot; a caption or mark written meanwhile must survive."""
    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")
        row_id = recorder.record_character_started(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project_id="flow-project-resync",
            entity_id="entity-resync",
            name="Nora",
            source="prompts",
            model="NARWHAL",
        )

        def complete() -> None:
            recorder.record_character_completed(
                row_id=row_id, workflow_ids=["wf-resync"], primary_media_ids=["media-resync"]
            )

        complete()
        assert repo.mark_asset_missing_remote("default", "media-resync")
        complete()

        assert repo.list_missing_remote_media("default", "flow-project-resync") == ("media-resync",)
