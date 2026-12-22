"""``gflow reconcile <id>`` and its MCP twin ``gflow_reconcile_task`` (#1199)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main
from gflow_cli.data.store import DataStore
from gflow_cli.errors import EXIT_CODE_MAP, MediaAttributionError
from gflow_cli.mcp.reconcile_tools import gflow_reconcile_task
from gflow_cli.worker.queue import QueueRepository
from tests.services.test_reconcile import (  # noqa: F401 - db is a fixture
    M1,
    PROJECT,
    Flow,
    db,
    frame,
    seed,
    video_record,
)

# Some tests settle one row two or three times: a fixed number of lookups by id.
pytestmark = pytest.mark.sharpit(allow_n_plus_one=True)

_UNSETTLED = EXIT_CODE_MAP[MediaAttributionError]


def _run(*args: str) -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(main, ["reconcile", *args, "--json"])
    return result.exit_code, json.loads(result.stdout)


def _plain(*args: str) -> tuple[int, str]:
    result = CliRunner().invoke(main, ["reconcile", *args])
    return result.exit_code, " ".join(result.stdout.split())


def test_a_settled_job_exits_zero_with_the_outcome(
    db: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed(db)
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))

    code, doc = _run("job")

    assert code == 0
    reason = doc.pop("reason")
    assert PROJECT in reason and "gflow data download" not in reason  # no catalog row to use
    assert doc == {
        "status": "ok",
        "task_id": "job",
        "outcome": "completed",
        "state": "completed",
        "previous_state": "indeterminate",
        "changed": True,
        "charged": "yes",
        "next_action": "none",
        "project_id": PROJECT,
        "media_ids": [M1],
    }


@pytest.mark.parametrize(
    ("status", "outcome", "next_action"), [(2, "running", "wait"), (None, "unknown", "reconcile")]
)
def test_an_unsettled_job_exits_non_zero_and_never_says_uncharged(
    db: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    status: int | None,
    outcome: str,
    next_action: str,
) -> None:
    seed(db)
    Flow(monkeypatch, frame(media=[video_record(M1, status)] if status else []))

    code, doc = _run("job")

    assert code == _UNSETTLED
    assert (doc["outcome"], doc["charged"], doc["next_action"]) == (outcome, "maybe", next_action)
    assert doc["error"]["exit_code"] == _UNSETTLED
    assert (doc["error"]["charged"], doc["error"]["next_action"]) == ("maybe", next_action)

    code, text = _plain("job")
    assert code == _UNSETTLED
    assert "Nothing changed" in text


def test_a_known_charge_is_the_same_in_the_error_envelope(
    db: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed(db, end="failed")
    with DataStore.open(db) as store:
        QueueRepository(store).update_task_status(
            "job", "failed", error={"charged": "yes", "next_action": "reconcile"}
        )
    Flow(monkeypatch, frame())

    code, doc = _run("job")

    assert code == _UNSETTLED
    assert (doc["charged"], doc["error"]["charged"]) == ("yes", "yes")


def test_a_second_cancel_reports_what_reconcile_recorded(
    db: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed(db, end="abandoned")
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))
    _run("job")

    result = CliRunner().invoke(main, ["cancel", "job", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == {
        "status": "ok",
        "task_id": "job",
        "state": "abandoned",
        "previous_state": "abandoned",
        "outcome": "completed",
        "charged": "yes",
        "next_action": "none",
    }
    plain = CliRunner().invoke(main, ["cancel", "job"])
    assert "reconcile found it completed" in " ".join(plain.stdout.split())


def test_plain_and_id_output(
    db: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed(db)
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))

    code, text = _plain("job")
    assert code == 0 and "job is completed" in text and M1 in text

    code, text = _plain("job")  # settled already
    assert code == 0 and "Nothing changed" in text

    code, text = _plain("job", "-o", "id")
    assert (code, text) == (0, "job")


def test_an_unknown_id_is_an_error_document(db: Path) -> None:  # noqa: F811
    code, doc = _run("nope")
    assert code == 1
    assert doc["error"]["type"].endswith("/task-not-found")


def test_the_mcp_twin_returns_the_same_document(
    db: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed(db, end="abandoned")
    Flow(monkeypatch, frame(media=[video_record(M1, 3)]))

    reply = asyncio.run(gflow_reconcile_task(task_id="job"))
    _, cli = _run("job")

    assert reply["status"] == "ok" and reply["changed"] is True
    assert (reply["outcome"], reply["state"]) == ("completed", "abandoned")
    differs = {"changed", "reason"}
    assert {k: v for k, v in reply.items() if k not in differs} == {
        k: v for k, v in cli.items() if k not in differs
    }


def test_the_mcp_twin_reports_an_unknown_id_as_an_error(db: Path) -> None:  # noqa: F811
    reply = asyncio.run(gflow_reconcile_task(task_id="nope"))
    assert reply["status"] == "error"
    assert reply["error"]["type"].endswith("/task-not-found")
