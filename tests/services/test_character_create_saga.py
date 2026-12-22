"""Tests for the character_create saga (services/character_create.py).

All tests use fully-mocked client + recorder — no DB, no live Flow calls.

Scenarios covered:
  happy face-only (#1):  create_entity → record_started → generate(0) →
                          commit → patch → record_completed
  face+body (#2):        two sequential generates, body carries face_media_id,
                          patch gets both workflow ids
  recovery entity (#3):  incomplete row found → create_entity NOT called;
                          both slots missing → both generates called
  recovery face (#4):    incomplete row with face already recorded → face
                          generate NOT called; body still runs (if body given)
  binding error (#5):    generate_character_image raises WireFormatError →
                          patch NOT called, exception re-raised, partial
                          state preserved via record_character_partial
  sequential (#22):      body generate starts only after face commit finishes
                          (call-order assertion, no asyncio.gather leakage)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, call

import pytest
import structlog

from gflow_cli.api.character import CharacterCreateResult, CharacterImageRequest
from gflow_cli.errors import ConfigurationError, UiSelectorDriftError, WireFormatError
from gflow_cli.services.character_create import character_create

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

PROFILE_NAME = "default"
PROFILE_DIR = Path("/tmp/profile_default")
PROJECT_ID = "proj-123"
ENTITY_ID = "entity-abc"
NAME = "Alice"
WF0 = "wf-face-0"
M0 = "media-face-0"
WF1 = "wf-body-1"
M1 = "media-body-1"
ROW_ID = "row-001"

FACE_REQ = CharacterImageRequest(prompt="a fantasy face", model="nano2")
BODY_REQ = CharacterImageRequest(prompt="a fantasy body", model="nano2")


def _make_client(
    *,
    entity_id: str = ENTITY_ID,
    face_result: tuple[str, str, str | None] = (WF0, M0, "/tmp/face_slot0.png"),
    body_result: tuple[str, str, str | None] = (WF1, M1, "/tmp/body_slot1.png"),
    generate_side_effect: Exception | None = None,
) -> MagicMock:
    client = MagicMock()
    client.create_entity = AsyncMock(return_value=entity_id)
    if generate_side_effect is not None:
        client.generate_character_image = AsyncMock(side_effect=generate_side_effect)
    else:
        client.generate_character_image = AsyncMock(side_effect=[face_result, body_result])
    client.commit_workflow = AsyncMock(return_value=None)
    client.patch_entity = AsyncMock(return_value=None)
    client.delete_characters = AsyncMock(return_value=None)
    # Default: the backend agrees nothing was bound. Tests that model a
    # generation which succeeded server-side override this explicitly.
    client.get_character = AsyncMock(
        return_value=MagicMock(workflow_ids=(), thumbnail_media_id=None)
    )
    return client


def _make_recorder(*, row_id: str = ROW_ID) -> MagicMock:
    recorder = MagicMock()
    recorder.record_character_started = MagicMock(return_value=row_id)
    recorder.record_character_partial = MagicMock(return_value=None)
    recorder.record_character_completed = MagicMock(return_value=None)
    recorder.record_character_abandoned = MagicMock(return_value=None)
    # By default: no prior incomplete op
    recorder.repository = MagicMock()
    recorder.repository.find_incomplete_character = MagicMock(return_value=None)
    return recorder


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _saga_kwargs(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = dict(
        profile_name=PROFILE_NAME,
        profile_dir=PROFILE_DIR,
        project_id=PROJECT_ID,
        name=NAME,
        face=FACE_REQ,
        body=None,
        voice=None,
        personality=None,
        locale="en-US",
    )
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Scenario #1: happy path — face-only
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_happy_face_only_call_order() -> None:
    """create_entity → record_started → generate(0) → commit → patch → record_completed."""
    client = _make_client()
    recorder = _make_recorder()

    result = await character_create(client, recorder, **_saga_kwargs())

    # Assert create_entity called once
    client.create_entity.assert_called_once_with(PROJECT_ID)

    # Assert record_started called BEFORE generate
    assert recorder.record_character_started.call_count == 1
    recorder.record_character_started.assert_called_once_with(
        profile_name=PROFILE_NAME,
        profile_dir=PROFILE_DIR,
        project_id=PROJECT_ID,
        entity_id=ENTITY_ID,
        name=NAME,
        model="NARWHAL",
    )

    # Assert generate called once (face only)
    assert client.generate_character_image.call_count == 1
    client.generate_character_image.assert_called_once_with(
        project_id=PROJECT_ID,
        entity_id=ENTITY_ID,
        req=FACE_REQ,
        image_reference_index=0,
        locale="en-US",
        format_prompt=False,
    )

    # commit_workflow called once with face
    client.commit_workflow.assert_called_once_with(WF0, project_id=PROJECT_ID, primary_media_id=M0)

    # patch called once with face workflow only
    client.patch_entity.assert_called_once_with(
        project_id=PROJECT_ID,
        entity_id=ENTITY_ID,
        display_name=NAME,
        workflow_ids=[WF0],
        voice=None,
        personality=None,
    )

    # record_completed called once, with the downloaded face image path
    recorder.record_character_completed.assert_called_once_with(
        row_id=ROW_ID,
        workflow_ids=[WF0],
        primary_media_ids=[M0],
        voice=None,
        personality=None,
        image_paths=["/tmp/face_slot0.png"],
        model="NARWHAL",
        slot_models=["NARWHAL"],
    )

    # Result DTO is correct
    assert isinstance(result, CharacterCreateResult)
    assert result.entity_id == ENTITY_ID
    assert result.project_id == PROJECT_ID
    assert result.workflow_ids == (WF0,)
    assert result.primary_media_ids == (M0,)
    assert result.name == NAME
    assert result.voice is None
    # The downloaded local image path is threaded into the result (face = slot 0)
    assert result.image_paths == ("/tmp/face_slot0.png",)


@pytest.mark.asyncio
async def test_checkpoint_retry_preserves_slot_models_after_first_write_fails() -> None:
    recorder = _make_recorder()
    recorder.record_character_partial.side_effect = [RuntimeError("checkpoint failed"), None]

    with pytest.raises(RuntimeError, match="checkpoint failed"):
        await character_create(_make_client(), recorder, **_saga_kwargs())

    retry = recorder.record_character_partial.call_args_list[1]
    assert retry.kwargs["slot_models"] == ["NARWHAL"]
    assert retry.kwargs["slot_timestamps"]


# ---------------------------------------------------------------------------
# Scenario #2: face + body — sequential, body carries face_media_id
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_face_and_body_sequential() -> None:
    """Two generates, body carries face_media_id, patch gets both workflow ids."""
    client = _make_client()
    recorder = _make_recorder()

    result = await character_create(client, recorder, **_saga_kwargs(body=BODY_REQ))

    # Both generates called
    assert client.generate_character_image.call_count == 2

    calls = client.generate_character_image.call_args_list

    # First call: face (idx 0)
    assert calls[0] == call(
        project_id=PROJECT_ID,
        entity_id=ENTITY_ID,
        req=FACE_REQ,
        image_reference_index=0,
        locale="en-US",
        format_prompt=False,
    )

    # Second call: body (idx 1) with face_media_id set
    body_req_sent = calls[1].kwargs["req"]
    assert body_req_sent.image_reference_index == 1
    assert body_req_sent.face_media_id == M0  # face media injected
    assert calls[1].kwargs["image_reference_index"] == 1

    # Two commits
    commit_calls = client.commit_workflow.call_args_list
    assert commit_calls[0] == call(WF0, project_id=PROJECT_ID, primary_media_id=M0)
    assert commit_calls[1] == call(WF1, project_id=PROJECT_ID, primary_media_id=M1)

    # patch gets both workflow ids
    client.patch_entity.assert_called_once_with(
        project_id=PROJECT_ID,
        entity_id=ENTITY_ID,
        display_name=NAME,
        workflow_ids=[WF0, WF1],
        voice=None,
        personality=None,
    )

    # Result carries both
    assert result.workflow_ids == (WF0, WF1)
    assert result.primary_media_ids == (M0, M1)


@pytest.mark.asyncio
async def test_body_generate_starts_after_face_commit() -> None:
    """Scenario #22: body generate must happen AFTER face commit, never concurrently."""
    call_order: list[str] = []

    async def _generate(
        *,
        project_id: str,
        entity_id: str,
        req: CharacterImageRequest,
        image_reference_index: int,
        locale: str,
        format_prompt: bool = False,
    ) -> tuple[str, str, str | None]:
        if image_reference_index == 0:
            call_order.append("generate_face")
            return (WF0, M0, "/tmp/face_slot0.png")
        call_order.append("generate_body")
        return (WF1, M1, "/tmp/body_slot1.png")

    async def _commit(wf_id: str, *, project_id: str, primary_media_id: str) -> None:
        if wf_id == WF0:
            call_order.append("commit_face")
        else:
            call_order.append("commit_body")

    client = MagicMock()
    client.create_entity = AsyncMock(return_value=ENTITY_ID)
    client.generate_character_image = AsyncMock(side_effect=_generate)
    client.commit_workflow = AsyncMock(side_effect=_commit)
    client.patch_entity = AsyncMock(return_value=None)

    recorder = _make_recorder()

    await character_create(client, recorder, **_saga_kwargs(body=BODY_REQ))

    assert call_order == ["generate_face", "commit_face", "generate_body", "commit_body"], (
        f"Expected sequential order, got: {call_order}"
    )


# ---------------------------------------------------------------------------
# Scenario #3: recovery — incomplete row, no ids yet → skip create_entity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_recovery_skips_create_entity_and_record_started() -> None:
    """Prior crash left STARTED row with entity_id but no workflow ids yet."""
    client = _make_client()
    recorder = _make_recorder()
    recorder.repository.find_incomplete_character = MagicMock(
        return_value={
            "row_id": ROW_ID,
            "entity_id": ENTITY_ID,
            "workflow_ids": [],
            "primary_media_ids": [],
        }
    )

    result = await character_create(client, recorder, **_saga_kwargs())

    # create_entity NOT called (reusing existing entity_id from row)
    client.create_entity.assert_not_called()
    # record_started NOT called (row already exists)
    recorder.record_character_started.assert_not_called()

    # generate still called for the missing face slot
    assert client.generate_character_image.call_count == 1

    # patch and record_completed still called
    client.patch_entity.assert_called_once()
    recorder.record_character_completed.assert_called_once()

    assert result.entity_id == ENTITY_ID
    assert result.workflow_ids == (WF0,)


# ---------------------------------------------------------------------------
# Scenario #4: recovery — face already recorded, skip face, do body
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_recovery_skips_face_when_already_recorded() -> None:
    """Prior crash after face-commit: entity + face already in the row."""
    client = _make_client()
    # Only one return value needed: the body generate
    client.generate_character_image = AsyncMock(return_value=(WF1, M1, "/tmp/body_slot1.png"))
    recorder = _make_recorder()
    recorder.repository.find_incomplete_character = MagicMock(
        return_value={
            "row_id": ROW_ID,
            "entity_id": ENTITY_ID,
            "workflow_ids": [WF0],
            "primary_media_ids": [M0],
        }
    )

    result = await character_create(client, recorder, **_saga_kwargs(body=BODY_REQ))

    # create_entity NOT called
    client.create_entity.assert_not_called()

    # generate called exactly ONCE (body only — face skipped)
    assert client.generate_character_image.call_count == 1
    body_call = client.generate_character_image.call_args
    assert body_call.kwargs["image_reference_index"] == 1
    assert body_call.kwargs["req"].face_media_id == M0

    # patch gets both workflow ids
    client.patch_entity.assert_called_once()
    patch_kwargs = client.patch_entity.call_args.kwargs
    assert patch_kwargs["workflow_ids"] == [WF0, WF1]

    assert result.workflow_ids == (WF0, WF1)
    assert result.primary_media_ids == (M0, M1)


@pytest.mark.asyncio
async def test_resume_failure_without_new_generation_remains_unbilled() -> None:
    from gflow_cli.errors import is_retryable

    exc = UiSelectorDriftError(detail="entity patch drift", charged="no")
    client = _make_client()
    client.patch_entity = AsyncMock(side_effect=exc)
    recorder = _make_recorder()
    recorder.repository.find_incomplete_character = MagicMock(
        return_value={
            "row_id": ROW_ID,
            "entity_id": ENTITY_ID,
            "workflow_ids": [WF0],
            "primary_media_ids": [M0],
        }
    )

    with pytest.raises(UiSelectorDriftError) as caught:
        await character_create(client, recorder, **_saga_kwargs())

    assert caught.value.charged == "no"
    assert is_retryable(caught.value) is False


# ---------------------------------------------------------------------------
# Scenario #5: WireFormatError → record partial state, patch NOT called
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wire_format_error_records_partial_does_not_patch() -> None:
    """generate_character_image raises WireFormatError → patch skipped, exception re-raised."""
    exc = WireFormatError(
        "parentEntityId mismatch: expected entity-abc got entity-other",
        route="test",
    )
    client = _make_client(generate_side_effect=exc)
    recorder = _make_recorder()

    with pytest.raises(WireFormatError):
        await character_create(client, recorder, **_saga_kwargs())

    # patch_entity must NOT have been called
    client.patch_entity.assert_not_called()
    # record_completed must NOT have been called
    recorder.record_character_completed.assert_not_called()
    # partial state persisted (empty list since generate raised before any ids)
    recorder.record_character_partial.assert_called_with(
        row_id=ROW_ID,
        workflow_ids=[],
        primary_media_ids=[],
    )


# ---------------------------------------------------------------------------
# Scenario #5b: WireFormatError on body → face already persisted
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wire_format_error_on_body_preserves_face_partial() -> None:
    """WireFormatError on body generate — face partial state must be preserved."""
    exc = WireFormatError(
        f"parentEntityId mismatch: expected {ENTITY_ID} got entity-other",
        route="test",
    )

    async def _generate_side_effect(**kwargs: object) -> tuple[str, str, str | None]:
        if kwargs.get("image_reference_index") == 0:
            return (WF0, M0, "/tmp/face_slot0.png")
        raise exc

    client = MagicMock()
    client.create_entity = AsyncMock(return_value=ENTITY_ID)
    client.generate_character_image = AsyncMock(side_effect=_generate_side_effect)
    client.commit_workflow = AsyncMock(return_value=None)
    client.patch_entity = AsyncMock(return_value=None)

    recorder = _make_recorder()

    with pytest.raises(WireFormatError):
        await character_create(client, recorder, **_saga_kwargs(body=BODY_REQ))

    # patch must NOT be called
    client.patch_entity.assert_not_called()
    # Last partial call must include the face ids
    last_partial = recorder.record_character_partial.call_args
    assert last_partial.kwargs["workflow_ids"] == [WF0]
    assert last_partial.kwargs["primary_media_ids"] == [M0]


@pytest.mark.asyncio
async def test_pre_submit_drift_on_body_keeps_image_run_uncharged() -> None:
    """Character image generation is free, including a completed face slot."""

    async def _generate_side_effect(**kwargs: object) -> tuple[str, str, str | None]:
        if kwargs.get("image_reference_index") == 0:
            return (WF0, M0, "/tmp/face_slot0.png")
        raise UiSelectorDriftError(detail="body model selector drift", charged="no")

    client = _make_client()
    client.generate_character_image = AsyncMock(side_effect=_generate_side_effect)
    with pytest.raises(UiSelectorDriftError) as info:
        await character_create(client, _make_recorder(), **_saga_kwargs(body=BODY_REQ))

    assert info.value.charged == "no"
    assert info.value.next_action == "none"
    client.delete_characters.assert_not_called()


@pytest.mark.asyncio
async def test_body_timeout_after_face_remains_retryable() -> None:
    from gflow_cli.errors import TransportTimeoutError, is_retryable

    async def _generate_side_effect(**kwargs: object) -> tuple[str, str, str | None]:
        if kwargs.get("image_reference_index") == 0:
            return (WF0, M0, "/tmp/face_slot0.png")
        raise TransportTimeoutError("body image request timed out")

    client = _make_client()
    client.generate_character_image = AsyncMock(side_effect=_generate_side_effect)
    with pytest.raises(TransportTimeoutError) as info:
        await character_create(client, _make_recorder(), **_saga_kwargs(body=BODY_REQ))

    assert info.value.charged == "maybe"
    assert is_retryable(info.value) is True


@pytest.mark.asyncio
async def test_commit_failure_after_image_generation_stays_uncharged() -> None:
    from gflow_cli.errors import GFlowError

    client = _make_client()
    client.commit_workflow = AsyncMock(side_effect=GFlowError("commit failed", charged="no"))

    with pytest.raises(GFlowError) as info:
        await character_create(client, _make_recorder(), **_saga_kwargs())

    assert info.value.charged == "no"


# ---------------------------------------------------------------------------
# Scenario: voice and personality forwarded
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_voice_and_personality_forwarded() -> None:
    client = _make_client()
    recorder = _make_recorder()

    await character_create(
        client,
        recorder,
        **_saga_kwargs(voice="kore", personality="brave and kind"),
    )

    client.patch_entity.assert_called_once_with(
        project_id=PROJECT_ID,
        entity_id=ENTITY_ID,
        display_name=NAME,
        workflow_ids=[WF0],
        voice="kore",
        personality="brave and kind",
    )
    recorder.record_character_completed.assert_called_once_with(
        row_id=ROW_ID,
        workflow_ids=[WF0],
        primary_media_ids=[M0],
        voice="kore",
        personality="brave and kind",
        image_paths=["/tmp/face_slot0.png"],
        model="NARWHAL",
        slot_models=["NARWHAL"],
    )


# ---------------------------------------------------------------------------
# Scenario: format_prompt forwarded to every generation slot
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_format_prompt_defaults_off_and_forwards_when_set() -> None:
    """``format_prompt`` reaches face AND body generation, and is off by default."""
    client = _make_client()
    recorder = _make_recorder()

    await character_create(client, recorder, **_saga_kwargs(body=BODY_REQ))
    assert all(
        c.kwargs["format_prompt"] is False for c in client.generate_character_image.call_args_list
    ), "format_prompt must default to False on every slot"

    client = _make_client()
    recorder = _make_recorder()

    await character_create(
        client,
        recorder,
        **_saga_kwargs(body=BODY_REQ, format_prompt=True),
    )
    calls = client.generate_character_image.call_args_list
    assert len(calls) == 2, "face + body slots both generate"
    assert all(c.kwargs["format_prompt"] is True for c in calls), (
        "format_prompt must be forwarded to both the face and body slot"
    )


# ---------------------------------------------------------------------------
# Orphan rollback: a failure with NOTHING to resume must not strand an entity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_zero_progress_failure_deletes_the_orphan_entity() -> None:
    """Face generation fails on the first slot → the free entity is rolled back.

    Nothing was spent and no workflow id exists, so the STARTED row buys the
    user no resume.  Keeping it strands an ``Untitled Character  refs=0`` in
    the project forever (the user retries under a different name, which misses
    ``find_incomplete_character``'s (project, name) key).
    """
    exc = WireFormatError("editor never became ready", route="test")
    client = _make_client(generate_side_effect=exc)
    recorder = _make_recorder()

    with pytest.raises(WireFormatError):
        await character_create(client, recorder, **_saga_kwargs())

    client.delete_characters.assert_awaited_once_with(PROJECT_ID, [ENTITY_ID])
    recorder.record_character_abandoned.assert_called_once_with(row_id=ROW_ID, exc=exc)


@pytest.mark.asyncio
async def test_partial_progress_failure_keeps_the_entity_for_resume() -> None:
    """Face succeeded, body failed → a credit was spent; the entity MUST survive."""
    exc = WireFormatError("body slot rejected", route="test")

    async def _generate_side_effect(**kwargs: object) -> tuple[str, str, str | None]:
        if kwargs.get("image_reference_index") == 0:
            return (WF0, M0, "/tmp/face_slot0.png")
        raise exc

    client = _make_client()
    client.generate_character_image = AsyncMock(side_effect=_generate_side_effect)
    recorder = _make_recorder()

    with pytest.raises(WireFormatError):
        await character_create(client, recorder, **_saga_kwargs(body=BODY_REQ))

    client.delete_characters.assert_not_called()
    recorder.record_character_abandoned.assert_not_called()
    last_partial = recorder.record_character_partial.call_args
    assert last_partial.kwargs["workflow_ids"] == [WF0]


@pytest.mark.asyncio
async def test_rollback_failure_never_masks_the_original_error() -> None:
    """batchDeleteAssets is best-effort — its own failure must stay invisible."""
    exc = WireFormatError("editor never became ready", route="test")
    client = _make_client(generate_side_effect=exc)
    client.delete_characters = AsyncMock(side_effect=RuntimeError("aisandbox 503"))
    recorder = _make_recorder()

    with pytest.raises(WireFormatError):
        await character_create(client, recorder, **_saga_kwargs())

    # The row is still flipped, so the dead entity_id stops being resumed.
    recorder.record_character_abandoned.assert_called_once_with(row_id=ROW_ID, exc=exc)


@pytest.mark.asyncio
async def test_rollback_spares_an_entity_the_backend_has_bound(monkeypatch: object) -> None:
    """Client-side "zero progress" is not proof the generation did not happen.

    Live 2026-09-06: a portrait generated fine on flow.google.com while the
    client timed out on the labs wire, so `workflow_ids` was empty HERE and
    non-empty on the entity. Deleting on that signal alone destroys finished,
    paid-for work. Ask the backend before rolling back.
    """
    exc = WireFormatError("labs wire never answered", route="test")
    client = _make_client(generate_side_effect=exc)
    client.get_character = AsyncMock(
        return_value=MagicMock(workflow_ids=("wf-bound-0",), thumbnail_media_id="m0")
    )
    recorder = _make_recorder()

    with pytest.raises(WireFormatError):
        await character_create(client, recorder, **_saga_kwargs())

    client.delete_characters.assert_not_called()
    recorder.record_character_abandoned.assert_not_called()


# ---------------------------------------------------------------------------
# #1811: a slot whose media id could not be read is reported, never cleared
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unread_body_media_id_warns_and_is_not_committed() -> None:
    """An empty media id names its slot in ``warnings`` and is never PATCHed onto Flow."""
    client = _make_client(body_result=(WF1, "", None))
    recorder = _make_recorder()

    result = await character_create(client, recorder, **_saga_kwargs(body=BODY_REQ))

    # Committing "" would clear the primaryMediaId Flow already gave the workflow.
    assert client.commit_workflow.call_args_list == [
        call(WF0, project_id=PROJECT_ID, primary_media_id=M0)
    ]
    assert result.workflow_ids == (WF0, WF1)
    assert [(w["type"], w["slot"], w["workflow_id"]) for w in result.warnings] == [
        ("character_media_unread", "body", WF1)
    ]
    assert "could not read its media id" in result.warnings[0]["message"]


@pytest.mark.asyncio
async def test_read_media_ids_carry_no_warning() -> None:
    client = _make_client()
    result = await character_create(client, _make_recorder(), **_saga_kwargs(body=BODY_REQ))
    assert result.warnings == ()


@pytest.mark.asyncio
async def test_a_resumed_slot_without_a_media_id_warns_again() -> None:
    """#1811: a slot recorded with an empty media id is still reported on resume."""
    client = _make_client()
    recorder = _make_recorder()
    recorder.repository.find_incomplete_character = MagicMock(
        return_value={
            "row_id": ROW_ID,
            "entity_id": ENTITY_ID,
            "workflow_ids": [WF0, WF1],
            "primary_media_ids": [M0, ""],
        }
    )

    result = await character_create(client, recorder, **_saga_kwargs(body=BODY_REQ))

    client.generate_character_image.assert_not_called()
    assert [(w["slot"], w["workflow_id"]) for w in result.warnings] == [("body", WF1)]


@pytest.mark.asyncio
@pytest.mark.usefixtures("no_retired_models")
async def test_a_retiring_character_model_warns_once_for_face_and_body() -> None:
    """#2048: the saga is what `character create` (labs) and movie characters both call."""
    face = CharacterImageRequest(prompt="a face", model="nanopro")
    body = CharacterImageRequest(prompt="a body", model="nanopro")
    with structlog.testing.capture_logs() as logs:
        await character_create(
            _make_client(), _make_recorder(), **_saga_kwargs(face=face, body=body)
        )
    assert [e["model"] for e in logs if e["event"] == "model.retiring"] == ["GEM_PIX_2"]


def _profile_without_nano_pro() -> Path:
    """A profile whose fresh catalog no longer lists Nano Banana Pro (#2068)."""
    from datetime import UTC, datetime

    from gflow_cli.api.model_catalog import ModelFamily
    from gflow_cli.config import get_settings
    from gflow_cli.services.model_catalog import record_families
    from tests._catalog_costs import LIVE_KEYS

    pdir = get_settings().profile_subdir("default")
    pdir.mkdir(parents=True, exist_ok=True)
    listed = [ModelFamily(key, key, True, None) for key in LIVE_KEYS]
    assert record_families(pdir, listed, observed_at=datetime.now(UTC), listed=frozenset(LIVE_KEYS))
    return pdir


_PRO_FACE = CharacterImageRequest(prompt="a face", model="nano-pro")
_PRO_BODY = CharacterImageRequest(prompt="a body", model="nano-pro")


@pytest.mark.parametrize("face", [_PRO_FACE, FACE_REQ], ids=["face", "body-only"])
@pytest.mark.usefixtures("no_retired_models")
async def test_a_retired_character_model_is_refused_before_the_entity(
    face: CharacterImageRequest,
) -> None:
    client = _make_client()
    with pytest.raises(ConfigurationError, match="no longer lists"):
        await character_create(
            client,
            _make_recorder(),
            **_saga_kwargs(face=face, body=_PRO_BODY, profile_dir=_profile_without_nano_pro()),
        )
    client.create_entity.assert_not_called()
    client.generate_character_image.assert_not_called()


@pytest.mark.parametrize(
    ("done", "body", "refused"),
    [(1, None, False), (2, _PRO_BODY, False), (1, BODY_REQ, False), (1, _PRO_BODY, True)],
    ids=["face-done", "both-done", "body-on-a-live-model", "body-still-to-generate"],
)
@pytest.mark.usefixtures("no_retired_models")
async def test_resuming_a_character_checks_only_the_images_still_to_generate(
    done: int, body: CharacterImageRequest | None, refused: bool
) -> None:
    client = _make_client(face_result=(WF1, M1, None))
    recorder = _make_recorder()
    recorder.repository.find_incomplete_character.return_value = {
        "entity_id": ENTITY_ID,
        "row_id": ROW_ID,
        "workflow_ids": [WF0, WF1][:done],
        "primary_media_ids": [M0, M1][:done],
    }
    kwargs = _saga_kwargs(face=_PRO_FACE, body=body, profile_dir=_profile_without_nano_pro())
    if refused:
        with pytest.raises(ConfigurationError, match="no longer lists"):
            await character_create(client, recorder, **kwargs)
        client.generate_character_image.assert_not_called()
    else:
        result = await character_create(client, recorder, **kwargs)
        assert result.entity_id == ENTITY_ID


@pytest.mark.asyncio
@pytest.mark.usefixtures("no_retired_models")
async def test_resume_preserves_face_model_and_timestamp_across_model_change(
    tmp_path: Path,
) -> None:
    """Resuming under nano2 keeps an earlier nanopro face in Nano Banana Pro."""
    from datetime import UTC, datetime, timedelta

    from gflow_cli.data.recorder import OperationRecorder
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore
    from gflow_cli.services.image_usage import collect_image_usage

    db = tmp_path / "gflow.db"
    face_img = tmp_path / "face.png"
    body_img = tmp_path / "body.png"
    face_img.write_bytes(b"\x89PNG\r\n\x1a\nface")
    body_img.write_bytes(b"\x89PNG\r\n\x1a\nbody")
    expired = (
        (datetime.now(UTC) - timedelta(hours=30))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )

    with DataStore.open(db) as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")

        async def _fail_body(**kwargs: object) -> tuple[str, str, str]:
            if kwargs.get("image_reference_index") == 0:
                return (WF0, M0, str(face_img))
            raise WireFormatError("body interrupted", route="test")

        client1 = _make_client()
        client1.generate_character_image = AsyncMock(side_effect=_fail_body)
        with pytest.raises(WireFormatError):
            await character_create(
                client1,
                recorder,
                profile_name=PROFILE_NAME,
                profile_dir=tmp_path / "profile",
                project_id=PROJECT_ID,
                name=NAME,
                face=CharacterImageRequest(prompt="a face", model="nanopro"),
                body=CharacterImageRequest(prompt="a body", model="nanopro"),
            )

        # Age the initial face generation past the 24h window to simulate next-day resume.
        prior = repo.find_incomplete_character(PROJECT_ID, NAME)
        assert prior is not None
        store.conn.execute(
            "UPDATE operations "
            "SET started_at = ?, "
            "metadata_json = json_set(metadata_json, '$.slot_timestamps[0]', ?) "
            "WHERE id = ?",
            (expired, expired, prior["row_id"]),
        )
        store.conn.commit()

        client2 = _make_client()
        client2.generate_character_image = AsyncMock(return_value=(WF1, M1, str(body_img)))
        await character_create(
            client2,
            recorder,
            profile_name=PROFILE_NAME,
            profile_dir=tmp_path / "profile",
            project_id=PROJECT_ID,
            name=NAME,
            face=CharacterImageRequest(prompt="a face", model="nano2"),
            body=CharacterImageRequest(prompt="a body", model="nano2"),
        )

        asset_rows = {
            r["flow_media_id"]: r["model"]
            for r in store.conn.execute("SELECT flow_media_id, model FROM assets").fetchall()
        }

    assert asset_rows == {M0: "GEM_PIX_2", M1: "NARWHAL"}
    usage = collect_image_usage(profile=PROFILE_NAME, db_path=db)
    assert [(w["pool"], w["images"]) for w in usage["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 1),
    ]


@pytest.mark.asyncio
async def test_resume_prefix_row_leaves_recovered_face_unknown_and_counts_new_body(
    tmp_path: Path,
) -> None:
    """A pre-fix STARTED row without slot_models must not assign the retry's model to face."""
    from gflow_cli.data.recorder import OperationRecorder
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore
    from gflow_cli.services.image_usage import collect_image_usage

    db = tmp_path / "gflow.db"
    body_img = tmp_path / "body.png"
    body_img.write_bytes(b"\x89PNG\r\n\x1a\nbody")

    with DataStore.open(db) as store:
        repo = DataRepository(store)
        recorder = OperationRecorder(repo, prompt_mode="store")
        row_id = recorder.record_character_started(
            profile_name=PROFILE_NAME,
            profile_dir=tmp_path / "profile",
            project_id=PROJECT_ID,
            entity_id=ENTITY_ID,
            name=NAME,
        )
        recorder.record_character_partial(
            row_id=row_id,
            workflow_ids=[WF0],
            primary_media_ids=[M0],
        )

        client = _make_client()
        client.generate_character_image = AsyncMock(return_value=(WF1, M1, str(body_img)))
        await character_create(
            client,
            recorder,
            profile_name=PROFILE_NAME,
            profile_dir=tmp_path / "profile",
            project_id=PROJECT_ID,
            name=NAME,
            face=CharacterImageRequest(prompt="a face", model="nano2"),
            body=CharacterImageRequest(prompt="a body", model="nano2"),
        )

        asset_rows = {
            r["flow_media_id"]: r["model"]
            for r in store.conn.execute("SELECT flow_media_id, model FROM assets").fetchall()
        }

    assert asset_rows == {M1: "NARWHAL"}
    usage = collect_image_usage(profile=PROFILE_NAME, db_path=db)
    assert [(w["pool"], w["images"]) for w in usage["windows"]] == [
        ("Nano Banana 2.1 & 2 Lite", 1),
    ]
