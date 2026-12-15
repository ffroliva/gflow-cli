"""Atomic-claim tests for QueueRepository (Task C3, design spec §4).

A claim holds a ``BEGIN IMMEDIATE`` transaction that selects the oldest
pending row (or a requested task id), decodes+validates its payload via the
C2 codec, fails an invalid row WITHOUT launching a browser, and otherwise
transitions exactly that row ``pending`` -> ``processing`` with claimant
metadata. See ``tests/worker/test_queue_multiprocess.py`` for the two-process
contention proof.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from gflow_cli.data.store import DataStore
from gflow_cli.worker.queue import QueueRepository, QueueTask, make_checkpoint_document


@pytest.fixture
def store(tmp_path: Path) -> Iterator[DataStore]:
    db = DataStore.open(tmp_path / "gflow_test.db")
    db.conn.execute(
        "INSERT INTO profiles(name, profile_dir, first_seen_at) "
        "VALUES ('profile', 'C:/profiles/profile', '2026-07-19T00:00:00Z')"
    )
    try:
        yield db
    finally:
        db.close()


def fail_if_called(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("browser client must not be constructed at claim time")


def _claim_next(repo: QueueRepository, profile: str, claimant: str) -> QueueTask | None:
    with repo.hold_next_pending(profile, claimant) as task:
        return task


def test_hold_next_pending_changes_only_one_row(store: DataStore) -> None:
    repo = QueueRepository(store)
    repo.enqueue_task("a", "profile", "t2i", {"prompt": "a"})

    first = _claim_next(repo, "profile", "one")
    assert first is not None
    assert first.task_id == "a"
    assert first.status == "processing"

    assert _claim_next(repo, "profile", "two") is None


def test_claim_sets_claimant_metadata(store: DataStore) -> None:
    repo = QueueRepository(store)
    repo.enqueue_task("a", "profile", "t2i", {"prompt": "a"})

    claimed = _claim_next(repo, "profile", "worker-7")
    assert claimed is not None
    assert claimed.claimant == "worker-7"
    assert claimed.claimed_at is not None

    persisted = repo.get_task("a")
    assert persisted is not None
    assert persisted.status == "processing"
    assert persisted.claimant == "worker-7"


def test_hold_next_pending_empty_returns_none(store: DataStore) -> None:
    repo = QueueRepository(store)
    assert _claim_next(repo, "profile", "one") is None


def test_invalid_payload_fails_without_browser_launch(
    store: DataStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = QueueRepository(store)
    repo.enqueue_task("bad", "profile", "t2i", {"schema_version": 99})
    monkeypatch.setattr("gflow_cli.worker.daemon.FlowApiClient", fail_if_called)

    assert _claim_next(repo, "profile", "one") is None

    failed = repo.get_task("bad")
    assert failed is not None
    assert failed.status == "failed"
    assert failed.error is not None
    # detail is redacted and never echoes the payload
    assert failed.error.get("type", "").endswith("queue-schema")
    # §6.5 (S24): persisted error payload carries the shared retryable flag —
    # a malformed payload is terminal, never retryable.
    assert failed.error["retryable"] is False


def test_unknown_task_type_fails_at_claim(store: DataStore) -> None:
    repo = QueueRepository(store)
    repo.enqueue_task("weird", "profile", "nonsense", {"prompt": "x"})

    assert _claim_next(repo, "profile", "one") is None
    failed = repo.get_task("weird")
    assert failed is not None
    assert failed.status == "failed"


def test_hold_task_claims_by_id_and_rejects_reclaim(store: DataStore) -> None:
    repo = QueueRepository(store)
    repo.enqueue_task("first", "profile", "t2i", {"prompt": "a"})
    repo.enqueue_task("second", "profile", "t2i", {"prompt": "b"})

    with repo.hold_task("second", claimant="one") as claimed:
        assert claimed is not None
        assert claimed.task_id == "second"
        assert claimed.status == "processing"

    # first is untouched, still claimable
    assert repo.get_task("first").status == "pending"  # type: ignore[union-attr]
    # re-claiming an already-claimed task yields None
    with repo.hold_task("second", claimant="two") as reclaimed:
        assert reclaimed is None


def test_hold_task_missing_returns_none(store: DataStore) -> None:
    repo = QueueRepository(store)
    with repo.hold_task("ghost", claimant="one") as missing:
        assert missing is None


def test_hold_task_invalid_payload_fails(store: DataStore) -> None:
    repo = QueueRepository(store)
    repo.enqueue_task("bad", "profile", "t2i", {"schema_version": 99})

    with repo.hold_task("bad", claimant="one") as failed:
        assert failed is None
    failed = repo.get_task("bad")
    assert failed is not None
    assert failed.status == "failed"


def test_hold_task_releases_lease_when_claim_raises(
    store: DataStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = QueueRepository(store)
    repo.enqueue_task("claim-error", "profile", "t2i", {"prompt": "a"})
    original_claim_row = repo._claim_row

    def fail_claim(row: sqlite3.Row, claimant: str) -> QueueTask | None:
        raise RuntimeError("claim failed")

    with monkeypatch.context() as patch:
        patch.setattr(repo, "_claim_row", fail_claim)
        with pytest.raises(RuntimeError, match="claim failed"):
            with repo.hold_task("claim-error", claimant="one"):
                pass

    assert repo.get_task("claim-error").status == "pending"  # type: ignore[union-attr]
    monkeypatch.setattr(repo, "_claim_row", original_claim_row)
    with repo.hold_task("claim-error", claimant="two") as claimed:
        assert claimed is not None
        assert claimed.task_id == "claim-error"


def test_checkpoint_write_read_roundtrip(store: DataStore) -> None:
    repo = QueueRepository(store)
    repo.enqueue_task("a", "profile", "i2v", {"prompt": "a"})
    _claim_next(repo, "profile", "one")

    doc = make_checkpoint_document(
        claimant="one",
        phase="submit_attempted",
        may_have_spent=True,
        project_id="proj-xyz",
        operation_id="op-1",
        media_ids=("m1", "m2"),
        workflow_ids=("wf-1",),
    )
    repo.write_checkpoint("a", doc)

    read = repo.read_checkpoint("a")
    assert read is not None
    assert read["schema_version"] == 1
    assert read["claimant"] == "one"
    assert read["phase"] == "submit_attempted"
    assert read["may_have_spent"] is True
    assert read["project_id"] == "proj-xyz"
    assert read["operation_id"] == "op-1"
    assert read["media_ids"] == ["m1", "m2"]
    assert read["workflow_ids"] == ["wf-1"]
    # no secrets / prompt text ever in the checkpoint document
    keys = set(read)
    assert "prompt" not in keys
    assert not any("cookie" in k or "token" in k or "url" in k for k in keys)

    task = repo.get_task("a")
    assert task is not None
    assert task.checkpoint == read


def test_indeterminate_status_is_accepted(store: DataStore) -> None:
    repo = QueueRepository(store)
    repo.enqueue_task("a", "profile", "t2i", {"prompt": "a"})
    _claim_next(repo, "profile", "one")
    # the extended state machine allows processing -> indeterminate
    repo.update_task_status("a", status="indeterminate")
    task = repo.get_task("a")
    assert task is not None
    assert task.status == "indeterminate"


def test_status_update_clears_completed_error_and_preserves_gemini_error(store: DataStore) -> None:
    from gflow_cli.services.image_ports import GEMINI_PROFILE

    store.conn.execute(
        "INSERT INTO profiles(name, profile_dir, first_seen_at) "
        "VALUES (?, 'gemini.api', '2026-07-19T00:00:00Z')",
        (GEMINI_PROFILE,),
    )
    repo = QueueRepository(store)
    repo.enqueue_task("completed", "profile", "t2i", {"prompt": "a"})
    repo.update_task_status("completed", status="failed", error={"message": "old"})
    repo.update_task_status("completed", status="completed")

    completed = repo.get_task("completed")
    assert completed is not None
    assert completed.error is None

    repo.enqueue_task("gemini", GEMINI_PROFILE, "t2i", {"prompt": "b"})
    repo.update_task_status("gemini", status="failed", gemini_error={"message": "Gemini"})
    gemini = repo.get_task("gemini")
    assert gemini is not None
    assert gemini.error == {"message": "Gemini"}


def test_recovery_after_submit_refused_marks_failed_not_indeterminate(
    store: DataStore, tmp_path: Path
) -> None:
    from gflow_cli.api.dto import GenerationCheckpoint
    from gflow_cli.worker.daemon import FlowWorker
    from gflow_cli.worker.queue import recover_processing

    repo = QueueRepository(store)
    repo.enqueue_task("task-refused", "profile", "t2v", {"prompt": "a prompt"})
    claimed = _claim_next(repo, "profile", "worker-1")
    assert claimed is not None

    worker = FlowWorker("profile", str(tmp_path / "gflow_test.db"))
    try:
        project_holder: list[str | None] = [None]

        def save_checkpoint(
            phase: str,
            *,
            may_have_spent: bool,
            operation_id: str | None = None,
            media_ids: tuple[str, ...] = (),
            workflow_ids: tuple[str, ...] = (),
            catalog_operation_id: str | None = None,
        ) -> None:
            worker.repo.update_checkpoint(
                "task-refused",
                claimant="worker-1",
                phase=phase,
                may_have_spent=may_have_spent,
                project_id=project_holder[0],
                operation_id=operation_id,
                media_ids=media_ids,
                workflow_ids=workflow_ids,
                catalog_operation_id=catalog_operation_id,
            )

        observer = worker.checkpoint_observer(
            "task-refused",
            claimant="worker-1",
            project_id=project_holder,
            save_checkpoint=save_checkpoint,
        )

        observer(GenerationCheckpoint(phase="submit_attempted"))
        observer(GenerationCheckpoint(phase="submit_refused"))

        counts = recover_processing(repo, "profile")
        assert counts["failed"] == 1
        assert counts["indeterminate"] == 0

        task = repo.get_task("task-refused")
        assert task is not None
        assert task.status == "failed"
        assert task.error is not None
        assert task.error["charged"] == "no"
    finally:
        worker.close()
