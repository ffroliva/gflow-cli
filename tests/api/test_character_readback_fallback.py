"""The migrated host answers on its own wire, so the ENTITY is the result (#703).

Live 2026-09-06 on ``ci-probe`` (a moved account), a character portrait generation
completed end to end on ``flow.google.com`` — and gflow reported failure. The
driver reached the editor, selected the model, typed the prompt and submitted;
then it waited 180 s for ``aisandbox .../flowMedia:batchGenerateImages``, the
**labs** wire, which that frontend never calls. Reading the entity back from the
backend immediately afterwards returned::

    {"workflow_ids": ["04654114-…"], "thumbnail_media_id": "7e27413f-…"}

Both ids the saga needs, already bound to the entity, while the client raised
``TimeoutError``. The fix is not to decode ``flow.google.com``'s ``batchexecute``
rpcid ``ogiZ0b`` envelope — it is to ask the backend what it did. The ids come
from the entity itself, so binding is proven **by construction**, which is a
stronger guarantee than the labs path's self-reported ``parentEntityId``.

Evidence: ``scripts/dev/spike_migrated_character_ogiz0b_schema.py``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

import gflow_cli.api._flow_characters as fc
from gflow_cli.api.character import Character, CharacterImageRequest

PROJECT = "proj-1"
ENTITY = "ent-1"
WF0 = "04654114-5889-4014-baac-8daeb406f5d3"
MEDIA0 = "7e27413f-1841-440e-88ab-bb54e34d8e2d"

REQ = CharacterImageRequest(prompt="a calm portrait", model="nano2")
_PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


def _character(*, workflow_ids: tuple[str, ...], thumb: str | None) -> Character:
    return Character(
        entity_id=ENTITY,
        display_name="Untitled Character",
        project_id=PROJECT,
        workflow_ids=workflow_ids,
        voice=None,
        personality=None,
        thumbnail_media_id=thumb,
    )


def _client(monkeypatch: pytest.MonkeyPatch, *, transport_exc: Exception | None) -> Any:
    """A FlowApiClient with its transport stubbed and REST reads faked."""
    from gflow_cli.api.client import FlowApiClient

    client = FlowApiClient.__new__(FlowApiClient)
    client._account_locale = "en"  # noqa: SLF001
    transport = MagicMock()
    if transport_exc is not None:
        transport.generate_character_images = AsyncMock(side_effect=transport_exc)
    client.transport = transport
    return client


@pytest.mark.asyncio
async def test_labs_wire_timeout_falls_back_to_reading_the_entity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timeout on the labs wire is not a failure if the backend bound the work."""
    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0))

    wf, media, path = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT,
        entity_id=ENTITY,
        req=REQ,
        image_reference_index=0,
    )

    assert wf == WF0
    assert media == MEDIA0
    # No settings/download stubbed here, so the fetch degrades — which is the
    # point: the ids survive a download that cannot run.
    assert path is None
    client.get_character.assert_awaited()


@pytest.mark.asyncio
async def test_timeout_with_an_unbound_entity_still_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No workflow on the entity means the generation really did not happen.

    The fallback must never invent success — if the backend has nothing for this
    slot, the original timeout is the honest answer.
    """
    monkeypatch.setattr(fc, "_ENTITY_READBACK_SETTLE_S", 0.0)
    monkeypatch.setattr(fc, "_ENTITY_READBACK_INTERVAL_S", 0.0)
    exc = TimeoutError("No batchGenerateImages response")
    client = _client(monkeypatch, transport_exc=exc)
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(), thumb=None))

    with pytest.raises(TimeoutError):
        await client._generate_character_image_impl(  # noqa: SLF001
            project_id=PROJECT,
            entity_id=ENTITY,
            req=REQ,
            image_reference_index=0,
        )


@pytest.mark.asyncio
async def test_fallback_reads_the_slot_it_generated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Slot 1 (body) must take workflow_ids[1], not the face's id."""
    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(
        return_value=_character(workflow_ids=(WF0, "wf-body-1"), thumb=MEDIA0)
    )

    wf, _media, _path = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT,
        entity_id=ENTITY,
        req=REQ,
        image_reference_index=1,
    )

    assert wf == "wf-body-1"


@pytest.mark.asyncio
async def test_a_slot_the_entity_does_not_hold_reads_as_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The slot reader holds its own bound: too few workflows is None, not IndexError."""
    client = _client(monkeypatch, transport_exc=None)
    client._read_character_slot_entity = AsyncMock(  # noqa: SLF001
        return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0)
    )

    slot = await client._character_slot_from_entity(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, image_reference_index=1
    )

    assert slot is None


@pytest.mark.asyncio
async def test_a_failing_readback_does_not_mask_the_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The read-back is a rescue attempt; its own fault must not replace the cause."""
    monkeypatch.setattr(fc, "_ENTITY_READBACK_SETTLE_S", 0.0)
    monkeypatch.setattr(fc, "_ENTITY_READBACK_INTERVAL_S", 0.0)
    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(side_effect=RuntimeError("trpc 500"))

    with pytest.raises(TimeoutError):
        await client._generate_character_image_impl(  # noqa: SLF001
            project_id=PROJECT,
            entity_id=ENTITY,
            req=REQ,
            image_reference_index=0,
        )


@pytest.mark.asyncio
async def test_fallback_downloads_the_portrait_by_media_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """The read-back path must still put a file on disk (#703).

    Binding ids without a file left `image_paths: [null]`, so `--output` got
    nothing on the migrated host. `media.getMediaUrlRedirect` DOES resolve a
    migrated portrait id — probed live 2026-09-06 on the Naia Verde portrait:
    HTTP 200, 696 767 bytes, JFIF magic. (The 404 that
    `migrated_composer.py` records for that route was measured on a *video*
    media id; it does not generalise.)
    """
    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0))
    client.settings = MagicMock(output_dir=tmp_path)
    downloaded: list[tuple[str, Any]] = []

    async def _download(name: str, out_path: Any) -> Any:
        downloaded.append((name, out_path))
        return out_path

    client.download = AsyncMock(side_effect=_download)

    _wf, _media, path = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT,
        entity_id=ENTITY,
        req=REQ,
        image_reference_index=0,
    )

    assert downloaded and downloaded[0][0] == MEDIA0
    assert path is not None, "read-back path must return the downloaded file"


@pytest.mark.asyncio
async def test_a_failed_download_still_returns_the_bound_ids(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A missing file is a degraded success, never a lost character.

    The ids are what bind the portrait to the entity; the local copy is a
    convenience. Losing the ids over a CDN hiccup would strand a generation the
    user already paid quota for.
    """
    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0))
    client.settings = MagicMock(output_dir=tmp_path)
    client.download = AsyncMock(side_effect=RuntimeError("CDN 503"))

    wf, media, path = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT,
        entity_id=ENTITY,
        req=REQ,
        image_reference_index=0,
    )

    assert (wf, media) == (WF0, MEDIA0)
    assert path is None


@pytest.mark.asyncio
async def test_a_failed_download_logs_the_error_class_not_the_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """The engine's message quotes the signed link; a logged traceback would carry it."""
    from structlog.testing import capture_logs

    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0))
    client.settings = MagicMock(output_dir=tmp_path)
    client.download = AsyncMock(
        side_effect=RuntimeError("read ECONNRESET GET https://x/y?Signature=SECRET")
    )

    with capture_logs() as logs:
        await client._generate_character_image_impl(  # noqa: SLF001
            project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=0
        )

    failed = [e for e in logs if e["event"] == "character.result_read_back_download_failed"]
    assert failed
    assert all(not e.get("exc_info") for e in failed)
    assert "SECRET" not in str(logs)
    assert failed[0]["error_type"] == "RuntimeError"


@pytest.mark.asyncio
async def test_each_slot_gets_its_own_media_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """Slot 1 must not inherit the face's media id (#703).

    The entity exposes a single ``thumbnail_media_id`` — the portrait. Returning
    it for every slot made the body slot claim the face's media, and the saga
    then PATCHed that id onto the body workflow through ``commit_workflow``,
    which writes ``metadata.primaryMediaId``. Confirmed live 2026-09-06: after a
    full create, the body workflow ``0e8e2a8e…`` carried the FACE's media
    ``4daaf9ed…`` with an updateTime matching the run, while its own
    ``displayName``/``batchId`` proved the body image had generated correctly.

    Flow already sets each workflow's own ``primaryMediaId``, so read it from
    the project listing instead of guessing — which also makes the subsequent
    commit a no-op rather than a corruption.
    """
    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(
        return_value=_character(workflow_ids=(WF0, "wf-body-1"), thumb=MEDIA0)
    )
    client.settings = MagicMock(output_dir=tmp_path)
    client.download = AsyncMock(side_effect=lambda _n, out: out)
    client.fetch_project_listing = AsyncMock(
        return_value={
            "result": {
                "data": {
                    "json": {
                        "projectContents": {
                            "workflows": [
                                {"name": WF0, "metadata": {"primaryMediaId": MEDIA0}},
                                {"name": "wf-body-1", "metadata": {"primaryMediaId": "media-body"}},
                            ]
                        }
                    }
                }
            }
        }
    )

    _wf, media, _path = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT,
        entity_id=ENTITY,
        req=REQ,
        image_reference_index=1,
    )

    assert media == "media-body", f"slot 1 took the face's media id: {media}"


@pytest.mark.asyncio
async def test_a_refused_listing_under_a_labs_pin_is_empty_and_logged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """#1811: under ``flow_host=labs.google`` a refused labs listing is not routed to Zzl0ze.

    The body slot then has no safe fallback (the thumbnail is the face's), so it
    comes back with an empty media id and no file, and the miss is logged with
    the workflow it concerns; the saga turns that empty id into a user warning.
    """
    from structlog.testing import capture_logs

    from gflow_cli.errors import WireFormatError

    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(
        return_value=_character(workflow_ids=(WF0, "wf-body-1"), thumb=MEDIA0)
    )
    client.settings = MagicMock(output_dir=tmp_path, flow_host="labs.google")
    client.download = AsyncMock()
    client.fetch_project_listing = AsyncMock(
        side_effect=WireFormatError(detail="HTTP 404", route="projectInitialData")
    )

    with capture_logs() as logs:
        result = await client._generate_character_image_impl(  # noqa: SLF001
            project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=1
        )

    assert result == ("wf-body-1", "", None)
    client.download.assert_not_awaited()
    [event] = [e for e in logs if e["event"] == "character.workflow_media_lookup_failed"]
    assert (event["log_level"], event["workflow_id"], event["project_id"]) == (
        "warning",
        "wf-body-1",
        PROJECT,
    )


def _served_host_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, *, flow_host: str, listing: Any
) -> Any:
    from gflow_cli.api.transports.migrated_character import ProjectRead

    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(
        return_value=_character(workflow_ids=(WF0, "wf-body-1"), thumb=MEDIA0)
    )
    client.settings = MagicMock(output_dir=tmp_path, flow_host=flow_host)
    client.download = AsyncMock(side_effect=lambda _n, out: out)
    client.fetch_project_listing = listing
    client._read_migrated_project = AsyncMock(  # noqa: SLF001
        return_value=ProjectRead(
            characters=(), voices=(), primary_media_ids={"wf-body-1": "media-body"}
        )
    )
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 404])
async def test_a_refused_labs_listing_reads_the_media_id_from_zzl0ze(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, status: int
) -> None:
    """#1811: under ``auto`` the labs refusal falls back to flow.google.com's ``Zzl0ze``."""
    from gflow_cli.errors import WireFormatError

    refused = WireFormatError(detail=f"HTTP {status}", route="projectInitialData")
    refused.status = status
    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="auto", listing=AsyncMock(side_effect=refused)
    )

    result = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=1
    )

    assert result[:2] == ("wf-body-1", "media-body")
    client._read_migrated_project.assert_awaited_once_with(PROJECT)  # noqa: SLF001


@pytest.mark.asyncio
async def test_a_flow_google_com_pin_reads_zzl0ze_without_the_labs_listing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    listing = AsyncMock(side_effect=AssertionError("labs listing must not be read"))
    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="flow.google.com", listing=listing
    )

    result = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=1
    )

    assert result[:2] == ("wf-body-1", "media-body")
    listing.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failing_zzl0ze_read_leaves_the_media_id_empty_and_logged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from structlog.testing import capture_logs

    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="flow.google.com", listing=AsyncMock()
    )
    client._read_migrated_project = AsyncMock(side_effect=TimeoutError("no Zzl0ze"))  # noqa: SLF001

    with capture_logs() as logs:
        result = await client._generate_character_image_impl(  # noqa: SLF001
            project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=1
        )

    assert result == ("wf-body-1", "", None)
    assert [
        e["workflow_id"] for e in logs if e["event"] == "character.workflow_media_lookup_failed"
    ] == ["wf-body-1"]


@pytest.mark.asyncio
async def test_zzl0ze_is_read_again_until_the_workflow_is_listed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """#1811: Zzl0ze lags writes, so a workflow missing from the first read is re-read."""
    from gflow_cli.api import _flow_characters
    from gflow_cli.api.transports.migrated_character import ProjectRead

    monkeypatch.setattr(_flow_characters, "_MEDIA_ID_REREAD_S", 0.0)
    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="flow.google.com", listing=AsyncMock()
    )
    client._read_migrated_project = AsyncMock(  # noqa: SLF001
        side_effect=[
            ProjectRead(characters=(), voices=()),
            ProjectRead(characters=(), voices=(), primary_media_ids={"wf-body-1": "media-body"}),
        ]
    )

    result = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=1
    )

    assert result[:2] == ("wf-body-1", "media-body")
    assert client._read_migrated_project.await_count == 2  # noqa: SLF001


@pytest.mark.asyncio
async def test_a_workflow_never_listed_gives_up_at_the_settle_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from gflow_cli.api import _flow_characters
    from gflow_cli.api.transports.migrated_character import ProjectRead

    monkeypatch.setattr(_flow_characters, "_MEDIA_ID_REREAD_S", 0.0)
    monkeypatch.setattr(_flow_characters, "_MEDIA_ID_SETTLE_S", 0.0)
    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="flow.google.com", listing=AsyncMock()
    )
    client._read_migrated_project = AsyncMock(  # noqa: SLF001
        return_value=ProjectRead(characters=(), voices=())
    )

    result = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=1
    )

    assert result == ("wf-body-1", "", None)
    # A deadline already passed allows the one read and no re-read.
    assert client._read_migrated_project.await_count == 1  # noqa: SLF001


@pytest.mark.asyncio
async def test_a_malformed_labs_listing_degrades_to_an_empty_media_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="auto", listing=AsyncMock(return_value=["not", "trpc"])
    )

    result = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=1
    )

    assert result == ("wf-body-1", "", None)


def test_the_settle_window_is_the_read_settle_window() -> None:
    """#1811: Zzl0ze reads lag writes by up to about 60 s; give up no sooner than the editor."""
    from gflow_cli.api import _flow_characters
    from gflow_cli.api.transports.migrated_character import READ_SETTLE_S

    assert _flow_characters._MEDIA_ID_SETTLE_S == READ_SETTLE_S  # noqa: SLF001
    assert _flow_characters._MEDIA_ID_REREAD_S == 5.0  # noqa: SLF001


@pytest.mark.asyncio
async def test_the_entity_reads_zzl0ze_is_reused_and_labs_is_not_asked_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """#1811: get_character's own Zzl0ze read already lists the workflow; no second read."""
    from gflow_cli.api.transports.migrated_character import ProjectRead

    listing = AsyncMock(side_effect=AssertionError("labs listing must not be read again"))
    client = _served_host_client(monkeypatch, tmp_path, flow_host="auto", listing=listing)

    async def get_character(project_id: str, *, entity_id: str) -> Any:
        client._fresh_project_read = (  # noqa: SLF001
            project_id,
            ProjectRead(characters=(), voices=(), primary_media_ids={"wf-body-1": "media-body"}),
        )
        return _character(workflow_ids=(WF0, "wf-body-1"), thumb=MEDIA0)

    client.get_character = get_character

    result = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=1
    )

    assert result[:2] == ("wf-body-1", "media-body")
    listing.assert_not_awaited()
    client._read_migrated_project.assert_not_awaited()  # noqa: SLF001


def _never_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.api import _flow_characters

    async def no_sleep(_s: float) -> None:
        raise AssertionError("the lookup must not wait for a re-read")

    monkeypatch.setattr(_flow_characters.asyncio, "sleep", no_sleep)


@pytest.mark.asyncio
async def test_the_face_slot_takes_the_thumbnail_without_waiting_for_the_listing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """#1811: slot 0 is the entity's thumbnail; one read, then the thumbnail, no 90 s poll."""
    from structlog.testing import capture_logs

    from gflow_cli.api.transports.migrated_character import ProjectRead

    _never_sleep(monkeypatch)
    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="flow.google.com", listing=AsyncMock()
    )
    client._read_migrated_project = AsyncMock(  # noqa: SLF001
        return_value=ProjectRead(characters=(), voices=())
    )

    with capture_logs() as logs:
        result = await client._generate_character_image_impl(  # noqa: SLF001
            project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=0
        )

    assert result[:2] == (WF0, MEDIA0)
    assert client._read_migrated_project.await_count == 1  # noqa: SLF001
    assert not [e for e in logs if e["log_level"] == "warning"]


@pytest.mark.asyncio
async def test_a_capped_listing_is_not_read_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """#1811: a first page at the measured size cannot list more on a re-read."""
    from structlog.testing import capture_logs

    from gflow_cli.api.transports.migrated_character import ProjectRead
    from gflow_cli.services.catalog_sync import ZZL0ZE_LARGEST_MEASURED

    _never_sleep(monkeypatch)
    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="flow.google.com", listing=AsyncMock()
    )
    client._read_migrated_project = AsyncMock(  # noqa: SLF001
        return_value=ProjectRead(characters=(), voices=(), item_count=ZZL0ZE_LARGEST_MEASURED)
    )

    with capture_logs() as logs:
        result = await client._generate_character_image_impl(  # noqa: SLF001
            project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=1
        )

    assert result == ("wf-body-1", "", None)
    assert client._read_migrated_project.await_count == 1  # noqa: SLF001
    [event] = [e for e in logs if e["event"] == "character.workflow_media_listing_capped"]
    assert event["workflow_id"] == "wf-body-1"


@pytest.mark.asyncio
async def test_a_failed_re_read_keeps_the_settle_window_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """#1811: one failed re-read inside the window is retried, not the end of the lookup."""
    from structlog.testing import capture_logs

    from gflow_cli.api import _flow_characters
    from gflow_cli.api.transports.migrated_character import ProjectRead

    monkeypatch.setattr(_flow_characters, "_MEDIA_ID_REREAD_S", 0.0)
    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="flow.google.com", listing=AsyncMock()
    )
    client._read_migrated_project = AsyncMock(  # noqa: SLF001
        side_effect=[
            ProjectRead(characters=(), voices=()),
            TimeoutError("no Zzl0ze"),
            ProjectRead(characters=(), voices=(), primary_media_ids={"wf-body-1": "media-body"}),
        ]
    )

    with capture_logs() as logs:
        result = await client._generate_character_image_impl(  # noqa: SLF001
            project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=1
        )

    assert result[:2] == ("wf-body-1", "media-body")
    assert client._read_migrated_project.await_count == 3  # noqa: SLF001
    [waiting] = [e for e in logs if e["event"] == "character.workflow_media_waiting"]
    assert (waiting["log_level"], waiting["settle_s"]) == ("info", 90.0)


@pytest.mark.asyncio
async def test_a_migrated_project_read_is_kept_for_the_media_id_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1811: the read-back's own Zzl0ze read is the lookup's first read, taken once."""
    from gflow_cli.api.transports import migrated_character
    from gflow_cli.api.transports.migrated_character import ProjectRead

    read = ProjectRead(characters=(), voices=())
    monkeypatch.setattr(migrated_character, "read_project", AsyncMock(return_value=read))
    client = _client(monkeypatch, transport_exc=None)
    client._checkout_page = AsyncMock(return_value=MagicMock())  # noqa: SLF001
    client._checkin_page = MagicMock()  # noqa: SLF001

    assert await client._read_migrated_project(PROJECT) is read  # noqa: SLF001

    assert client._take_fresh_read("another-project") is None  # noqa: SLF001
    assert await client._read_migrated_project(PROJECT) is read  # noqa: SLF001
    assert client._take_fresh_read(PROJECT) is read  # noqa: SLF001
    assert client._take_fresh_read(PROJECT) is None  # noqa: SLF001


def test_parse_project_read_extracts_media_urls() -> None:
    """#1940: Zzl0ze slot 2 carries the authorized lh3 URL for each media UUID."""
    from gflow_cli.api.transports.migrated_character import parse_project_read

    lh3_url = "https://lh3.googleusercontent.com/asb/test-token-123"
    payload: list[Any] = [
        None,
        [[WF0, None, None, ["Portrait", [1, 2], None, None, MEDIA0]]],
        [
            [MEDIA0, PROJECT, WF0, None, None, [[1, 2], None, None, None, None, lh3_url]],
            ["not-a-uuid", PROJECT, WF0, None, None, [[1, 2], None, None, None, None, lh3_url]],
            [WF0, PROJECT, WF0, None, None, [[1, 2], None, None, None, None, "http://insecure"]],
        ],
        None,
        None,
        None,
        None,
        None,
    ]
    read = parse_project_read(payload)
    assert read.media_urls == {MEDIA0: lh3_url}


@pytest.mark.asyncio
async def test_character_slot_download_falls_back_to_migrated_url_on_labs_401(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    """#1940: HTTP 401 from labs media_download_url falls back to Zzl0ze's authorized URL."""
    from gflow_cli.api.transports.migrated_character import ProjectRead
    from gflow_cli.errors import AuthExpiredError

    lh3_url = "https://lh3.googleusercontent.com/asb/test-token-123"
    saved = tmp_path / "slot0.jpg"
    saved.write_bytes(_PNG)
    client = _served_host_client(monkeypatch, tmp_path, flow_host="auto", listing=AsyncMock())
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0))
    client._read_migrated_project = AsyncMock(  # noqa: SLF001
        return_value=ProjectRead(
            characters=(),
            voices=(),
            primary_media_ids={WF0: MEDIA0},
            media_urls={MEDIA0: lh3_url},
        )
    )

    async def fake_download(name_or_url: str, out_path: Any, **kw: Any) -> Any:
        if name_or_url == MEDIA0:
            raise AuthExpiredError("Authentication expired: HTTP 401", status=401)
        assert name_or_url == f"{lh3_url}=s0"
        assert kw == {"check_final_host": True}
        return saved

    client.download = AsyncMock(side_effect=fake_download)

    wf, media, path = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=0
    )

    assert (wf, media, path) == (WF0, MEDIA0, saved)
    assert client.download.await_count == 2


@pytest.mark.asyncio
async def test_character_slot_download_retains_ids_when_migrated_url_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    """#1940: when neither labs nor Zzl0ze yields a URL, retain ids and return None."""
    from gflow_cli.api.transports.migrated_character import ProjectRead
    from gflow_cli.errors import AuthExpiredError

    client = _served_host_client(monkeypatch, tmp_path, flow_host="auto", listing=AsyncMock())
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0))
    client._read_migrated_project = AsyncMock(  # noqa: SLF001
        return_value=ProjectRead(characters=(), voices=(), media_urls={})
    )
    client.download = AsyncMock(
        side_effect=AuthExpiredError("Authentication expired: HTTP 401", status=401)
    )

    wf, media, path = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=0
    )

    assert (wf, media, path) == (WF0, MEDIA0, None)


@pytest.mark.asyncio
async def test_migrated_media_url_refreshes_when_cache_lacks_media_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    """#1940: a same-project cache missing media_id must still consult a fresh Zzl0ze read."""
    from gflow_cli.api.transports.migrated_character import ProjectRead
    from gflow_cli.errors import AuthExpiredError

    fresh_url = "https://lh3.googleusercontent.com/asb/fresh-token"
    saved = tmp_path / "slot0.jpg"
    saved.write_bytes(_PNG)
    client = _served_host_client(monkeypatch, tmp_path, flow_host="auto", listing=AsyncMock())
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0))
    client._last_project_media_urls = (PROJECT, {})  # noqa: SLF001
    client._read_migrated_project = AsyncMock(  # noqa: SLF001
        return_value=ProjectRead(characters=(), voices=(), media_urls={MEDIA0: fresh_url})
    )

    async def fake_download(name_or_url: str, out_path: Any, **kw: Any) -> Any:
        if name_or_url == MEDIA0:
            raise AuthExpiredError("Authentication expired: HTTP 401", status=401)
        assert name_or_url == f"{fresh_url}=s0"
        return saved

    client.download = AsyncMock(side_effect=fake_download)

    wf, media, path = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=0
    )

    assert (wf, media, path) == (WF0, MEDIA0, saved)
    client._read_migrated_project.assert_awaited_once()  # noqa: SLF001


@pytest.mark.asyncio
async def test_cached_media_url_failure_falls_through_to_media_id_route(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    """#1940: if the cached migrated URL fails (e.g. 403), fall through to the media-ID route."""
    stale_url = "https://lh3.googleusercontent.com/asb/expired-token"
    saved = tmp_path / "slot0.jpg"
    saved.write_bytes(_PNG)
    client = _served_host_client(monkeypatch, tmp_path, flow_host="auto", listing=AsyncMock())
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0))
    client._last_project_media_urls = (PROJECT, {MEDIA0: stale_url})  # noqa: SLF001

    async def fake_download(name_or_url: str, out_path: Any, **kw: Any) -> Any:
        if name_or_url == f"{stale_url}=s0":
            raise RuntimeError(f"GET {stale_url}=s0 failed: HTTP 403")
        assert name_or_url == MEDIA0
        return saved

    client.download = AsyncMock(side_effect=fake_download)

    from structlog.testing import capture_logs

    with capture_logs() as logs:
        wf, media, path = await client._generate_character_image_impl(  # noqa: SLF001
            project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=0
        )

    assert (wf, media, path) == (WF0, MEDIA0, saved)
    assert client.download.await_count == 2
    assert stale_url not in str(logs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "expected_calls"),
    [
        (_PNG, ["migrated"]),  # an image: kept, the labs route is never asked
        (b"<!doctype html><title>Sign in</title>", ["migrated", MEDIA0]),  # not an image
    ],
)
async def test_cached_media_url_is_kept_only_when_it_returns_an_image(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    body: bytes,
    expected_calls: list[str],
) -> None:
    """#1940: a redirect that ends on a 200 page that is not an image is not a slot image."""
    url = "https://lh3.googleusercontent.com/asb/token"
    client = _served_host_client(monkeypatch, tmp_path, flow_host="auto", listing=AsyncMock())
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0))
    client._last_project_media_urls = (PROJECT, {MEDIA0: url})  # noqa: SLF001
    calls: list[str] = []

    async def fake_download(name_or_url: str, out_path: Any, **kw: Any) -> Any:
        calls.append("migrated" if name_or_url == f"{url}=s0" else name_or_url)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(body if name_or_url != MEDIA0 else _PNG)
        return out_path

    client.download = AsyncMock(side_effect=fake_download)

    _, _, path = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=0
    )

    assert calls == expected_calls
    assert path is not None
    assert path.read_bytes() == _PNG


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_off_google_migrated_url_is_never_fetched(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    cached: bool,
) -> None:
    """#1940: a Zzl0ze URL outside Google's hosts is refused before the cookie-bearing GET."""
    from gflow_cli.api.transports.migrated_character import ProjectRead
    from gflow_cli.errors import AuthExpiredError

    evil = "https://169.254.169.254.example/asb/token"
    client = _served_host_client(monkeypatch, tmp_path, flow_host="auto", listing=AsyncMock())
    client.get_character = AsyncMock(return_value=_character(workflow_ids=(WF0,), thumb=MEDIA0))
    if cached:
        client._last_project_media_urls = (PROJECT, {MEDIA0: evil})  # noqa: SLF001
    client._read_migrated_project = AsyncMock(  # noqa: SLF001
        return_value=ProjectRead(characters=(), voices=(), media_urls={MEDIA0: evil})
    )
    client.download = AsyncMock(
        side_effect=AuthExpiredError("Authentication expired: HTTP 401", status=401)
    )

    wf, media, path = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, req=REQ, image_reference_index=0
    )

    assert (wf, media, path) == (WF0, MEDIA0, None)
    fetched = [call.args[0] for call in client.download.await_args_list]
    assert fetched == [MEDIA0]


def test_full_size_media_url_appends_s0_and_preserves_existing_suffix() -> None:
    """#1940: a bare /asb/ URL gets =s0, a sized one has its spec replaced, others stay."""
    from gflow_cli.api._flow_characters import _full_size_media_url

    bare = "https://lh3.googleusercontent.com/asb/abc123"
    sized = "https://lh3.googleusercontent.com/asb/abc123=s1024"
    other = "https://example.com/image.jpg"
    assert _full_size_media_url(bare) == f"{bare}=s0"
    assert _full_size_media_url(sized) == f"{bare}=s0"
    assert _full_size_media_url(other) == other


@pytest.mark.asyncio
async def test_entity_readback_retries_until_slot_is_visible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Delayed entity index update is caught by bounded polling (#1938)."""
    monkeypatch.setattr(fc, "_ENTITY_READBACK_SETTLE_S", 5.0)
    monkeypatch.setattr(fc, "_ENTITY_READBACK_INTERVAL_S", 0.01)
    sleep_mock = AsyncMock()
    monkeypatch.setattr(fc.asyncio, "sleep", sleep_mock)

    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(
        side_effect=[
            _character(workflow_ids=(), thumb=None),
            _character(workflow_ids=(WF0,), thumb=MEDIA0),
        ]
    )
    client.workflow_primary_media_id = AsyncMock(return_value=MEDIA0)
    client._download_character_slot_image = AsyncMock(return_value=None)  # noqa: SLF001

    result = await client._generate_character_image_impl(  # noqa: SLF001
        project_id=PROJECT,
        entity_id=ENTITY,
        req=REQ,
        image_reference_index=0,
    )

    assert result == (WF0, MEDIA0, None)
    assert client.get_character.await_count == 2
    sleep_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_entity_readback_enforces_deadline_across_reads_and_sleeps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The budget is checked between reads and bounds the last sleep (#1938)."""
    monkeypatch.setattr(fc, "_ENTITY_READBACK_SETTLE_S", 1.0)
    monkeypatch.setattr(fc, "_ENTITY_READBACK_INTERVAL_S", 2.0)

    now = [0.0]

    class _FakeLoop:
        def time(self) -> float:
            return now[0]

    async def _fake_sleep(delay: float) -> None:
        now[0] += delay

    monkeypatch.setattr(fc.asyncio, "get_running_loop", lambda: _FakeLoop())
    sleep_mock = AsyncMock(side_effect=_fake_sleep)
    monkeypatch.setattr(fc.asyncio, "sleep", sleep_mock)

    async def _slow_get(*_: Any, **__: Any) -> Character:
        now[0] += 0.9
        return _character(workflow_ids=(), thumb=None)

    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = AsyncMock(side_effect=_slow_get)

    result = await client._read_character_slot_entity(  # noqa: SLF001
        project_id=PROJECT,
        entity_id=ENTITY,
        image_reference_index=0,
    )

    assert result is None
    assert client.get_character.await_count == 2
    sleep_mock.assert_awaited_once_with(pytest.approx(0.1, abs=1e-6))


@pytest.mark.asyncio
async def test_a_read_slower_than_the_budget_is_not_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow but successful first read still recovers the slot (#1938)."""
    monkeypatch.setattr(fc, "_ENTITY_READBACK_SETTLE_S", 0.01)

    async def _slow_get(*_: Any, **__: Any) -> Character:
        await asyncio.sleep(0.05)
        return _character(workflow_ids=(WF0,), thumb=MEDIA0)

    client = _client(monkeypatch, transport_exc=TimeoutError("No batchGenerateImages response"))
    client.get_character = _slow_get

    result = await client._read_character_slot_entity(  # noqa: SLF001
        project_id=PROJECT, entity_id=ENTITY, image_reference_index=0
    )

    assert result is not None
    assert result.workflow_ids == (WF0,)


@pytest.mark.asyncio
async def test_migrated_slot_download_retries_once_with_refreshed_url(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Transient Zzl0ze download failure retries once after clearing cached URL (#1938)."""
    monkeypatch.setattr(fc, "_SLOT_DOWNLOAD_RETRY_S", 0.0)
    sleep_mock = AsyncMock()
    monkeypatch.setattr(fc.asyncio, "sleep", sleep_mock)

    initial_url = "https://lh3.googleusercontent.com/asb/initial"
    refreshed_url = "https://lh3.googleusercontent.com/asb/refreshed"
    out_path = tmp_path / "slot0.png"

    def _download_side_effect(url: str, path: Path) -> Path:
        if url == initial_url:
            raise RuntimeError("transient 502")
        path.write_bytes(_PNG)
        return path

    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="flow.google.com", listing=AsyncMock()
    )
    client._download_migrated = AsyncMock(side_effect=_download_side_effect)  # noqa: SLF001
    client._migrated_media_url = AsyncMock(return_value=refreshed_url)  # noqa: SLF001
    client._last_project_media_urls = (PROJECT, {MEDIA0: initial_url})  # noqa: SLF001

    result = await client._download_migrated_with_retry(  # noqa: SLF001
        project_id=PROJECT,
        entity_id=ENTITY,
        slot=0,
        media_id=MEDIA0,
        out_path=out_path,
        initial_url=initial_url,
    )

    assert result == out_path
    assert out_path.read_bytes() == _PNG
    assert client._download_migrated.await_count == 2  # noqa: SLF001
    assert client._last_project_media_urls is None  # noqa: SLF001
    sleep_mock.assert_awaited_once_with(0.0)


@pytest.mark.asyncio
async def test_migrated_slot_download_degrades_to_none_when_retry_also_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Exhausted migrated slot download returns None rather than raising (#1938)."""
    monkeypatch.setattr(fc, "_SLOT_DOWNLOAD_RETRY_S", 0.0)
    sleep_mock = AsyncMock()
    monkeypatch.setattr(fc.asyncio, "sleep", sleep_mock)

    initial_url = "https://lh3.googleusercontent.com/asb/initial"
    refreshed_url = "https://lh3.googleusercontent.com/asb/refreshed"
    out_path = tmp_path / "slot0.png"

    client = _served_host_client(
        monkeypatch, tmp_path, flow_host="flow.google.com", listing=AsyncMock()
    )
    client._download_migrated = AsyncMock(  # noqa: SLF001
        side_effect=[RuntimeError("transient 502"), RuntimeError("still 502")]
    )
    client._migrated_media_url = AsyncMock(return_value=refreshed_url)  # noqa: SLF001

    result = await client._download_migrated_with_retry(  # noqa: SLF001
        project_id=PROJECT,
        entity_id=ENTITY,
        slot=0,
        media_id=MEDIA0,
        out_path=out_path,
        initial_url=initial_url,
    )

    assert result is None
    assert not out_path.exists()
    assert client._download_migrated.await_count == 2  # noqa: SLF001
