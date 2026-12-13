"""Unit tests for the partial-row download bookkeeping in ``character_create`` (#2012).

``_record_partial_with_download_status`` was split to bring its cognitive complexity
under SonarCloud's limit (python:S3776); these pin the behaviour it had before.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from gflow_cli.services import character_create as cc


def _record(**kwargs: Any) -> dict[str, Any]:
    recorder = MagicMock()
    cc._record_partial_with_download_status(  # pyright: ignore[reportPrivateUsage]
        recorder, row_id="row-1", **kwargs
    )
    recorder.record_character_partial.assert_called_once()
    return recorder.record_character_partial.call_args.kwargs


def test_fresh_row_records_saved_and_failed_slots(tmp_path: Any) -> None:
    face = tmp_path / "face.png"
    out = _record(
        workflow_ids=["wf-face", "wf-body"],
        primary_media_ids=["m-face", "m-body"],
        image_paths=[str(face), None],
    )
    assert out["row_id"] == "row-1"
    assert out["download_failed_slots"] == ["body"]
    assert out["slot_paths"] == {"face": str(face.resolve())}


def test_fresh_row_with_nothing_to_report_passes_none() -> None:
    out = _record(
        workflow_ids=["wf-face"],
        primary_media_ids=[""],
        image_paths=[None],
    )
    assert out["download_failed_slots"] is None
    assert out["slot_paths"] is None


@pytest.mark.parametrize("prior", [None, {}])
def test_missing_or_empty_prior_starts_from_scratch(prior: dict[str, object] | None) -> None:
    out = _record(
        workflow_ids=["wf-face"],
        primary_media_ids=["m-face"],
        image_paths=[None],
        prior=prior,
    )
    assert out["download_failed_slots"] == ["face"]


def test_resumed_row_keeps_prior_slots_and_only_records_new_ones(tmp_path: Any) -> None:
    body = tmp_path / "body.png"
    prior: dict[str, object] = {
        "workflow_ids": ["wf-face"],
        "download_failed_slots": ["face"],
        "slot_paths": {"face": "gs://bucket/face.png"},
    }
    out = _record(
        workflow_ids=["wf-face", "wf-body"],
        primary_media_ids=["m-face", "m-body"],
        # The face slot belongs to the prior run: a new path for it must be ignored.
        image_paths=[str(tmp_path / "ignored.png"), str(body)],
        prior=prior,
    )
    assert out["download_failed_slots"] == ["face"]
    assert out["slot_paths"] == {"face": "gs://bucket/face.png", "body": str(body.resolve())}
    # The prior row's own containers are not mutated.
    assert prior["download_failed_slots"] == ["face"]
    assert prior["slot_paths"] == {"face": "gs://bucket/face.png"}


def test_failed_slot_is_not_listed_twice() -> None:
    prior: dict[str, object] = {"workflow_ids": [], "download_failed_slots": ["face"]}
    out = _record(
        workflow_ids=["wf-face"],
        primary_media_ids=["m-face"],
        image_paths=[None],
        prior=prior,
    )
    assert out["download_failed_slots"] == ["face"]


def test_slots_past_face_and_body_are_ignored() -> None:
    out = _record(
        workflow_ids=["a", "b", "c"],
        primary_media_ids=["m-a", "m-b", "m-c"],
        image_paths=["gs://x/a.png", "gs://x/b.png", None],
    )
    assert out["download_failed_slots"] is None
    assert out["slot_paths"] == {"face": "gs://x/a.png", "body": "gs://x/b.png"}
