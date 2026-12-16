"""Unit tests for the partial-row download bookkeeping in ``character_create`` (#2012).

``_record_partial_with_download_status`` was split to bring its cognitive complexity
under SonarCloud's limit (python:S3776); these pin the behaviour it had before.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from gflow_cli.services import character_create as cc

if TYPE_CHECKING:
    from pathlib import Path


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


@pytest.mark.parametrize(
    "prior",
    [
        {"entity_id": "ent-1"},
        {"workflow_ids": [], "download_failed_slots": [], "slot_paths": {}},
        {"workflow_ids": None, "download_failed_slots": None, "slot_paths": None},
    ],
)
def test_resumed_row_with_no_slots_records_fresh_slots(
    tmp_path: Path, prior: dict[str, object]
) -> None:
    face = tmp_path / "face.png"
    out = _record(
        workflow_ids=["wf-face", "wf-body"],
        primary_media_ids=["m-face", "m-body"],
        image_paths=[str(face), None],
        prior=prior,
    )
    assert out["workflow_ids"] == ["wf-face", "wf-body"]
    assert out["primary_media_ids"] == ["m-face", "m-body"]
    assert out["download_failed_slots"] == ["body"]
    assert out["slot_paths"] == {"face": str(face.resolve())}


def test_all_slots_failed_records_both_and_omits_slot_paths() -> None:
    out = _record(
        workflow_ids=["wf-face", "wf-body"],
        primary_media_ids=["m-face", "m-body"],
        image_paths=[None, None],
    )
    assert out["download_failed_slots"] == ["face", "body"]
    assert out["slot_paths"] is None


def test_resumed_partial_save_keeps_prior_path_and_records_new_failure() -> None:
    prior: dict[str, object] = {
        "workflow_ids": ["wf-face"],
        "slot_paths": {"face": "gs://bucket/face.png"},
    }
    out = _record(
        workflow_ids=["wf-face", "wf-body"],
        primary_media_ids=["m-face", "m-body"],
        image_paths=[None, None],
        prior=prior,
    )
    assert out["download_failed_slots"] == ["body"]
    assert out["slot_paths"] == {"face": "gs://bucket/face.png"}
    assert prior["slot_paths"] == {"face": "gs://bucket/face.png"}


def test_resumed_row_with_all_slots_recorded_ignores_new_entries(tmp_path: Path) -> None:
    prior: dict[str, object] = {
        "workflow_ids": ["wf-face", "wf-body"],
        "download_failed_slots": ["body"],
        "slot_paths": {"face": "gs://bucket/face.png"},
    }
    out = _record(
        workflow_ids=["wf-face", "wf-body"],
        primary_media_ids=["m-face", "m-body"],
        image_paths=[None, str(tmp_path / "body.png")],
        prior=prior,
    )
    assert out["download_failed_slots"] == ["body"]
    assert out["slot_paths"] == {"face": "gs://bucket/face.png"}


def test_partial_save_skips_unread_media_slot_even_with_path(tmp_path: Path) -> None:
    face = tmp_path / "face.png"
    body = tmp_path / "body.png"
    out = _record(
        workflow_ids=["wf-face", "wf-body"],
        primary_media_ids=["", "m-body"],
        image_paths=[str(face), str(body)],
    )
    assert out["download_failed_slots"] is None
    assert out["slot_paths"] == {"body": str(body.resolve())}


def test_prior_failed_slot_saved_on_zero_workflow_resume_keeps_prior_failure(
    tmp_path: Path,
) -> None:
    face = tmp_path / "face.png"
    prior: dict[str, object] = {"workflow_ids": [], "download_failed_slots": ["face"]}
    out = _record(
        workflow_ids=["wf-face"],
        primary_media_ids=["m-face"],
        image_paths=[str(face)],
        prior=prior,
    )
    assert out["download_failed_slots"] == ["face"]
    assert out["slot_paths"] == {"face": str(face.resolve())}
    assert prior["download_failed_slots"] == ["face"]


def test_resumed_row_restores_the_saved_paths_of_its_slots(tmp_path: Path) -> None:
    """A retry keeps the path each recorded slot saved, so completion registers its file (#2111)."""
    face = tmp_path / "face.png"
    face.write_bytes(b"face")
    prior = {"workflow_ids": ["wf-face", "wf-body"], "slot_paths": {"face": str(face)}}

    paths = cc._prior_image_paths(prior, prior_wf_ids=["wf-face", "wf-body"])  # pyright: ignore[reportPrivateUsage]

    assert paths == [str(face), None]


def test_a_row_with_nothing_saved_restores_no_paths() -> None:
    assert cc._prior_image_paths(None, prior_wf_ids=[]) == []  # pyright: ignore[reportPrivateUsage]


def test_a_cloud_ref_is_not_restored_as_a_local_path() -> None:
    prior = {"workflow_ids": ["wf-face"], "slot_paths": {"face": "gs://bucket/face.png"}}

    assert cc._prior_image_paths(prior, prior_wf_ids=["wf-face"]) == [None]  # pyright: ignore[reportPrivateUsage]


def test_a_saved_path_whose_file_is_gone_is_not_restored(tmp_path: Path) -> None:
    prior = {"workflow_ids": ["wf-face"], "slot_paths": {"face": str(tmp_path / "gone.png")}}

    assert cc._prior_image_paths(prior, prior_wf_ids=["wf-face"]) == [None]  # pyright: ignore[reportPrivateUsage]
