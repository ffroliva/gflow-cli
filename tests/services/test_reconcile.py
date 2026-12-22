"""``services.reconcile``: settle a job whose outcome gflow lost, from Flow's listing (#1199).

The Flow read is replaced with a ``Zzl0ze`` frame; the video records inside it use the
captured record shape of ``tests/api/transports/test_batchexecute.py``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from gflow_cli._errors.base import is_marked_uncharged
from gflow_cli.api.video import GenerateVideoRequest, Mode, VideoStarted
from gflow_cli.config import reset_settings
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    ConfigurationError,
    NetworkError,
    TaskNotFoundError,
    WireFormatError,
)
from gflow_cli.mcp.tasks_extension import _mcp_status, _status_message
from gflow_cli.mcp.tools import task_payload
from gflow_cli.services import reconcile as mod
from gflow_cli.services.catalog_sync import ProjectGone
from gflow_cli.services.image_ports import GEMINI_PROFILE
from gflow_cli.services.reconcile import ReconcileResult, reconcile_task
from gflow_cli.worker.queue import QueueRepository, QueueTask, abort_task, mark_interrupted
from tests.api.transports.test_batchexecute import _record
from tests.worker.queue_helpers import claim_and_release_task

# Each test seeds, settles and re-reads one row: a fixed number of lookups by id.
pytestmark = pytest.mark.sharpit(allow_n_plus_one=True)

PROJECT = "11111111-1111-4111-8111-111111111111"
M1 = "aaaaaaaa-0000-4000-8000-000000000001"
M2 = "aaaaaaaa-0000-4000-8000-000000000002"
W1 = "bbbbbbbb-0000-4000-8000-000000000001"


def image_item(media_id: str, workflow_id: str = W1) -> list[Any]:
    return [workflow_id, None, None, ["a caption", None, None, None, media_id], PROJECT]


def video_record(media_id: str, status: int, error: tuple[int, str] | None = None) -> list[Any]:
    record = _record(status, error=error)
    record[2] = media_id
    return record


def frame(*, items: list[Any] | None = None, media: list[Any] | None = None) -> list[Any]:
    return [None, items or [], media or []]


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "queue.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(path))
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    reset_settings()
    with DataStore.open(path) as store:
        for name in ("default", GEMINI_PROFILE):
            store.conn.execute(
                "INSERT INTO profiles (name, first_seen_at) VALUES (?, CURRENT_TIMESTAMP)", (name,)
            )
    return path


def seed(
    db: Path,
    *,
    task_type: str = "t2v",
    media_ids: tuple[str, ...] = (M1,),
    phase: str = "remote_started",
    project_id: str | None = PROJECT,
    count: int = 1,
    end: str = "indeterminate",
    profile: str = "default",
) -> str:
    """One job that stopped after its submit, left in the state ``end`` names."""
    with DataStore.open(db) as store:
        repo = QueueRepository(store)
        repo.enqueue_task("job", profile, task_type, {"prompt": "p", "count": count})
        if end == "pending":
            return "job"
        claim_and_release_task(repo, "job", "worker")
        repo.update_checkpoint(
            "job",
            claimant="worker",
            phase=phase,
            may_have_spent=True,
            project_id=project_id,
            media_ids=media_ids,
        )
        if end == "abandoned":
            abort_task(repo, "job")
        elif end in ("indeterminate", "cancelled-indeterminate"):
            reason = "cancelled" if end.startswith("cancelled") else "worker crash"
            assert mark_interrupted(repo, "job", repo.read_checkpoint("job"), reason) == (
                "indeterminate"
            )
        else:
            repo.update_task_status("job", end)
    return "job"


def row(db: Path) -> QueueTask:
    with DataStore.open(db) as store:
        task = QueueRepository(store).get_task("job")
    assert task is not None
    return task


class Flow:
    """Stands in for the one browser-free read and records what it was asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, reply: Any) -> None:
        self.reply = reply
        self.calls: list[tuple[str, bool]] = []
        monkeypatch.setattr(mod, "read_project_contents_from_flow", self._read)

    async def _read(self, _profile_dir: Path, project_id: str, *, wire_reads: bool) -> object:
        self.calls.append((project_id, wire_reads))
        if callable(self.reply):
            self.reply()
            return frame(media=[video_record(M1, 3)])
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def run(task_id: str = "job") -> ReconcileResult:
    return asyncio.run(reconcile_task(task_id))


# --- settled -----------------------------------------------------------------------------


def test_a_finished_clip_settles_the_job_as_completed_and_billed(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db)
    flow = Flow(monkeypatch, frame(media=[video_record(M2, 5), video_record(M1, 3)]))

    result = run()

    assert flow.calls == [(PROJECT, True)]
    assert (result.outcome, result.state, result.previous_state) == (
        "completed",
        "completed",
        "indeterminate",
    )
    assert result.changed and result.charged == "yes" and result.next_action == "none"
    assert result.media_ids == (M1,)
    task = row(db)
    assert (task.status, task.flow_media_id, task.error) == ("completed", M1, None)


def test_the_download_command_is_named_for_a_catalogued_clip(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db)
    with DataStore.open(db) as store:
        OperationRecorder(DataRepository(store), prompt_mode="store").record_started_video(
            profile_name="default",
            profile_dir=db.parent,
            request=GenerateVideoRequest(prompt="p", mode=Mode.T2V),
            started=VideoStarted(media_id=M1, project_id=PROJECT, flow_operation_id="op"),
        )
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))

    assert f"`gflow data download {M1}`" in run().reason


def test_a_completed_job_with_no_local_file_says_so_over_mcp(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db)
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))
    run()

    assert _mcp_status(row(db)) == "completed"
    payload = task_payload("default", "job", db)
    assert payload["status"] == "completed" and payload["files"] == []
    assert payload["flow_media_id"] == M1
    assert [w["type"] for w in payload["warnings"]] == ["reconciled_without_download"]


def test_a_failed_clip_settles_the_job_as_failed_with_flows_reason(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db)
    Flow(monkeypatch, frame(media=[video_record(M1, 5, (3, "PUBLIC_ERROR_SAFETY"))]))

    result = run()

    # Same answer as a run that saw Flow fail an accepted job: it may have been billed.
    assert (result.outcome, result.charged, result.next_action) == ("failed", "maybe", "none")
    assert "PUBLIC_ERROR_SAFETY" in result.reason
    task = row(db)
    assert task.status == "failed" and task.error is not None
    assert "PUBLIC_ERROR_SAFETY" in task.error["detail"]
    assert (task.error["charged"], task.error["next_action"]) == ("maybe", "none")
    assert task.error["retryable"] is False


def test_every_listed_image_settles_an_image_job_uncharged(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db, task_type="i2i", media_ids=(M1, M2), count=2)
    Flow(monkeypatch, frame(items=[image_item(M1), image_item(M2)]))

    result = run()

    assert (result.outcome, result.charged) == ("completed", "no")  # quota, not credits
    assert row(db).flow_media_id == M1


def test_a_second_version_of_a_finished_clip_does_not_unsettle_it(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An extended clip keeps its media id and has one record per version (#1346)."""
    later = video_record(M1, 5)
    later[0] = W1
    seed(db)
    Flow(monkeypatch, frame(media=[later, video_record(M1, 3)]))

    assert run().outcome == "completed"


# --- a cancelled task stays cancelled over MCP (SEP-2663) --------------------------------


@pytest.mark.parametrize("end", ["abandoned", "cancelled-indeterminate"])
@pytest.mark.parametrize(
    ("status", "outcome", "charged"), [(3, "completed", "yes"), (5, "failed", "maybe")]
)
def test_a_cancelled_job_keeps_its_status_and_records_the_outcome(
    db: Path,
    monkeypatch: pytest.MonkeyPatch,
    end: str,
    status: int,
    outcome: str,
    charged: str,
) -> None:
    seed(db, end=end)
    before = row(db)
    assert _mcp_status(before) == "cancelled"
    error = _REFUSED if outcome == "failed" else None
    flow = Flow(monkeypatch, frame(media=[video_record(M1, status, error)]))

    result = run()

    after = row(db)
    assert after.status == before.status == result.state
    assert _mcp_status(after) == "cancelled"
    assert (result.outcome, result.charged, result.changed) == (outcome, charged, True)
    assert after.error is not None and after.error["reconciled"] == outcome
    assert (after.error["charged"], after.error["next_action"]) == (charged, "none")
    message = _status_message(after)
    assert message is not None and "Check the Flow project" not in message
    assert outcome in message

    again = run()  # already settled: echoed, with no second read
    assert (again.outcome, again.charged, again.changed) == (outcome, charged, False)
    assert len(flow.calls) == 1


# --- not settled -------------------------------------------------------------------------


@pytest.mark.parametrize("status", [2, 6])
def test_a_running_clip_leaves_the_job_unchanged(
    db: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    seed(db)
    before = row(db)
    Flow(monkeypatch, frame(media=[video_record(M1, status)]))

    result = run()

    assert (result.outcome, result.changed) == ("running", False)
    assert (result.charged, result.next_action) == ("maybe", "wait")
    assert row(db) == before


_FULL = [image_item(M1)] * 377
_REFUSED = (3, "PUBLIC_ERROR_SAFETY")


@pytest.mark.parametrize(
    ("job", "reply", "words"),
    [
        ({}, frame(), "does not list"),
        ({}, frame(items=[image_item(M2)]), "does not list"),
        ({"task_type": "t2i"}, frame(items=[image_item(M2)]), "does not list"),
        (
            {"media_ids": (M1, M2), "count": 2},
            frame(media=[video_record(M1, 3), video_record(M2, 5, _REFUSED)]),
            "different outcomes",
        ),
        # A status gflow has never seen, with no error from Flow, proves no failure.
        ({}, frame(media=[video_record(M1, 5)]), "with a status"),
        ({}, frame(items=_FULL, media=[video_record(M1, 5, _REFUSED)]), "may be incomplete"),
        (
            {"media_ids": (M1, M2), "count": 2},
            frame(media=[video_record(M1, 3)]),
            "does not list",
        ),
        ({"task_type": "t2i"}, frame(items=[image_item(M2)] * 377), "may be incomplete"),
        ({}, ProjectGone(PROJECT), "no longer"),
    ],
)
def test_what_the_listing_cannot_prove_stays_unknown(
    db: Path, monkeypatch: pytest.MonkeyPatch, job: dict[str, Any], reply: Any, words: str
) -> None:
    seed(db, **job)
    before = row(db)
    Flow(monkeypatch, reply)

    result = run()

    assert (result.outcome, result.changed) == ("unknown", False)
    assert (result.charged, result.next_action) == ("maybe", "reconcile")
    assert words in result.reason
    assert row(db) == before


@pytest.mark.parametrize(
    ("job", "words"),
    [
        ({"media_ids": ()}, "no media id"),
        ({"phase": "submit_attempted"}, "before Flow answered"),
        ({"project_id": None}, "no project"),
        ({"task_type": "t2i", "media_ids": (M1,), "count": 4}, "1 of the 4"),
        ({"task_type": "movie"}, "movie"),
        ({"task_type": "edit"}, "edit"),
        ({"task_type": "extend"}, "extend"),
    ],
)
def test_a_job_with_nothing_to_look_up_stays_unknown_without_a_read(
    db: Path, monkeypatch: pytest.MonkeyPatch, job: dict[str, Any], words: str
) -> None:
    seed(db, **job)
    flow = Flow(monkeypatch, frame(media=[video_record(M1, 3)]))

    result = run()

    assert result.outcome == "unknown" and words in result.reason
    assert flow.calls == [] and row(db).status == "indeterminate"


@pytest.mark.parametrize("end", ["pending", "completed", "failed"])
def test_any_other_status_is_echoed_unchanged(
    db: Path, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    seed(db, end=end)
    flow = Flow(monkeypatch, frame())

    result = run()

    assert (result.outcome, result.state, result.changed) == (None, end, False)
    assert flow.calls == []


def test_a_late_media_id_on_an_abandoned_job_is_a_handle(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker that outlived the cancel still records its media id (#1198)."""
    seed(db, end="abandoned", media_ids=())
    with DataStore.open(db) as store:
        QueueRepository(store).update_task_status("job", "completed", flow_media_id=M1)
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))

    assert run().outcome == "completed"


def test_a_late_media_id_counts_when_the_checkpoint_after_the_submit_was_lost(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the checkpoint's own ids can belong to an earlier call; the row's cannot."""
    earlier = "bbbbbbbb-0000-4000-8000-000000000002"
    seed(db, end="abandoned", phase="submit_attempted", media_ids=(earlier,))
    with DataStore.open(db) as store:
        QueueRepository(store).update_task_status("job", "completed", flow_media_id=M1)
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))

    result = run()

    assert (result.outcome, result.media_ids) == ("completed", (M1,))


def test_a_row_that_changed_during_the_read_is_not_overwritten(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db)

    def someone_else() -> None:
        with DataStore.open(db) as store:
            QueueRepository(store).update_task_status("job", "failed", error={"detail": "theirs"})

    Flow(monkeypatch, someone_else)

    result = run()

    assert (result.outcome, result.state, result.changed) == (None, "failed", False)
    assert row(db).error == {"detail": "theirs"}


def test_a_job_that_changed_with_the_same_status_is_not_overwritten(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker that outlived the cancel writes its checkpoint; the status stays abandoned."""
    seed(db, end="abandoned")

    def its_worker() -> None:
        with DataStore.open(db) as store:
            QueueRepository(store).update_checkpoint(
                "job",
                claimant="worker",
                phase="completed",
                may_have_spent=True,
                project_id=PROJECT,
                media_ids=(M1,),
                workflow_ids=(W1,),
            )

    Flow(monkeypatch, its_worker)

    result = run()

    assert (result.outcome, result.charged, result.changed) == ("unknown", "maybe", False)
    checkpoint = row(db).checkpoint
    assert checkpoint is not None and checkpoint["phase"] == "completed"
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))
    assert run().outcome == "completed"


# --- lost jobs that are not indeterminate or abandoned -----------------------------------


def test_a_failed_job_that_says_reconcile_is_settled(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A poll that timed out after the submit is stored as failed, with maybe / reconcile."""
    seed(db, end="failed")
    with DataStore.open(db) as store:
        QueueRepository(store).update_task_status(
            "job", "failed", error={"charged": "maybe", "next_action": "reconcile"}
        )
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))

    result = run()

    assert (result.outcome, result.previous_state, result.charged) == ("completed", "failed", "yes")
    assert (row(db).status, row(db).error) == ("completed", None)


def test_a_failed_job_known_to_be_uncharged_is_left_alone(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db, end="failed")
    with DataStore.open(db) as store:
        QueueRepository(store).update_task_status(
            "job", "failed", error={"charged": "no", "next_action": "reconcile"}
        )
    flow = Flow(monkeypatch, frame())

    result = run()

    assert (result.outcome, result.charged, result.changed) == (None, "no", False)
    assert result.next_action == "none"  # "reconcile" would send an agent round in circles
    assert flow.calls == []


def test_an_unproven_job_known_to_be_charged_stays_charged(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clip was made and its download failed; a listing without it proves nothing."""
    seed(db, end="failed")
    with DataStore.open(db) as store:
        QueueRepository(store).update_task_status(
            "job", "failed", error={"charged": "yes", "next_action": "reconcile"}
        )
    Flow(monkeypatch, frame())

    result = run()

    assert (result.outcome, result.charged) == ("unknown", "yes")

    Flow(monkeypatch, NetworkError(detail="connection reset"))
    with pytest.raises(NetworkError) as caught:
        run()
    assert caught.value.charged == "yes"


def test_classifying_a_dead_job_is_reported_as_a_change(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db, end="processing")
    Flow(monkeypatch, frame())

    result = run()

    assert (result.outcome, result.state, result.previous_state, result.changed) == (
        "unknown",
        "indeterminate",
        "processing",
        True,
    )


def test_a_job_whose_process_died_is_settled(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seed(db, end="processing")
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))

    result = run()

    assert (result.outcome, result.previous_state, result.changed) == (
        "completed",
        "processing",
        True,
    )
    assert row(db).status == "completed"


def test_a_job_that_died_before_its_submit_is_recorded_as_not_charged(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db, end="processing", phase="claimed")
    flow = Flow(monkeypatch, frame())

    result = run()

    assert (result.state, result.previous_state, result.changed) == ("failed", "processing", True)
    assert result.charged == "no" and flow.calls == []


def test_a_job_still_running_in_gflow_is_left_alone(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with DataStore.open(db) as store:
        repo = QueueRepository(store)
        repo.enqueue_task("job", "default", "t2v", {"prompt": "p", "count": 1})
        flow = Flow(monkeypatch, frame())
        with repo.hold_task("job", "worker"):
            result = run()

    assert (result.outcome, result.state, result.changed) == (None, "processing", False)
    assert "still" in result.reason and flow.calls == []


def test_a_video_job_without_a_recorded_project_uses_the_catalogs(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A video job given no project lets the client create one, which only the catalog records."""
    seed(db, project_id=None)
    with DataStore.open(db) as store:
        OperationRecorder(DataRepository(store), prompt_mode="full").record_started_video(
            profile_name="default",
            profile_dir=db.parent / "profile_default",
            request=GenerateVideoRequest(prompt="p", mode=Mode.T2V),
            started=VideoStarted(media_id=M1, project_id=PROJECT),
        )
    flow = Flow(monkeypatch, frame(media=[video_record(M1, 3)]))

    result = run()

    assert (result.outcome, result.project_id) == ("completed", PROJECT)
    assert flow.calls == [(PROJECT, True)]


def test_a_finished_result_settles_even_in_a_listing_that_may_be_cut(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db)
    Flow(monkeypatch, frame(items=_FULL, media=[video_record(M1, 3)]))

    assert run().outcome == "completed"


# --- refused -----------------------------------------------------------------------------


def test_an_unknown_id_is_task_not_found(db: Path) -> None:
    with pytest.raises(TaskNotFoundError, match="nope"):
        run("nope")


def test_a_gemini_job_is_refused(db: Path) -> None:
    seed(db, task_type="t2i", profile=GEMINI_PROFILE)
    with pytest.raises(ConfigurationError, match="Gemini"):
        run()
    assert row(db).status == "indeterminate"


def test_the_direct_read_switched_off_is_a_typed_error_that_names_the_setting(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(db)
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "0")
    reset_settings()

    with pytest.raises(ConfigurationError) as caught:
        run()

    assert caught.value.charged == "maybe"
    assert "GFLOW_CLI_WIRE_READS=1" in str(caught.value.to_problem_details())
    assert row(db).status == "indeterminate"


@pytest.mark.parametrize(
    "reply", [{"not": "a listing"}, NetworkError("offline"), RuntimeError("not a gflow error")]
)
def test_a_failed_read_settles_nothing_and_never_says_uncharged(
    db: Path, monkeypatch: pytest.MonkeyPatch, reply: Any
) -> None:
    seed(db)
    Flow(monkeypatch, reply)

    with pytest.raises((WireFormatError, NetworkError, RuntimeError)) as caught:
        run()

    # The read is free, but this field is read as the job's: "no" would invite a second charge.
    assert getattr(caught.value, "charged", "maybe") == "maybe"
    assert not is_marked_uncharged(caught.value)
    assert row(db).status == "indeterminate"
